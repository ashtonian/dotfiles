// Package plan turns the enabled features into what a machine should have:
// links, managed copies, generated outputs, local stubs, LaunchAgents, app
// settings and the features' own hooks and checks.
package plan

import (
	"bytes"
	"errors"
	"fmt"
	"maps"
	"os"
	"path"
	"path/filepath"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/ashtonian/dotfiles/internal/inventory"
	"github.com/ashtonian/dotfiles/internal/launchd"
	"github.com/ashtonian/dotfiles/internal/manifest"
	"github.com/ashtonian/dotfiles/internal/prefs"
	"github.com/ashtonian/dotfiles/internal/resolve"
)

// ErrPlan wraps failures caused by the features themselves, such as a missing
// source file or two features claiming one target.
var ErrPlan = errors.New("planning features")

// Env is where a plan lands and what it installs from.
type Env struct {
	Home         string // the user's home directory
	GeneratedDir string // where generated outputs go, such as ~/.config/dotfiles/generated
	GOOS         string
	// Roots are the checkouts the features come from, each with the files it
	// offers. A link or copy entry installs only those, so every checkout of
	// one revision installs the same files.
	Roots []Root
}

// Root is a checkout that holds features, and its installable files.
type Root struct {
	Dir   string
	Files *inventory.Files
}

// Link is a file in $HOME that should be a symlink to a tracked file.
type Link struct {
	Target, Source, Feature string
	// UnlessExists are absolute paths; while any exists, something else owns
	// Target and apply leaves it alone.
	UnlessExists []string
}

// Copy is a file in $HOME that should be a managed copy of a tracked file.
type Copy struct {
	Target, Source, Feature string
}

// File is a generated output.
type File struct {
	Path    string
	Content []byte
}

// Stub is a local entry point that must exist and contain Line; see
// manifest.Stub for Before and KeepExisting.
type Stub struct {
	Path, Line, Feature string
	Before              []string
	KeepExisting        bool
}

// LaunchAgent is a launchd job to install into ~/Library/LaunchAgents and load.
type LaunchAgent struct {
	Label   string
	Target  string // ~/Library/LaunchAgents/<Label>.plist
	Source  string // the template in the feature
	Content []byte // the template with $HOME replaced
	// Definition fingerprints the job Content defines (launchd.Definition):
	// a template change that leaves it alone needs no reload.
	Definition string
	Feature    string
	// KeepAlive marks a service launchd keeps running, which a reload
	// restarts, rather than a job that runs on a schedule and exits.
	KeepAlive bool
	// WhenExists are absolute paths that must all exist before the agent is
	// installed.
	WhenExists []string
	// LogDirs are the directories, under $HOME, of its StandardOutPath and
	// StandardErrorPath. launchd does not create them.
	LogDirs []string
}

// Pref is one app setting a feature owns; see package prefs.
type Pref struct {
	Store, Key string
	// Value is what the setting should be here: the feature's value, unless
	// a profile's or the machine manifest's [prefs] table overrides it. As
	// TOML decoded it.
	Value   any
	Feature string
	// Shared is the feature's own value, which an override replaces.
	Shared any
	// Origin is the layer Value comes from: empty for the feature's prefs
	// file, else "profile:<name>" or "machine".
	Origin string
	// File sets Value, and is what adopt rewrites: the feature's prefs file,
	// or the manifest whose [prefs] table overrides it.
	File string
}

// ID names the setting in reports, the state file, `dotfiles adopt` and
// [prefs] overrides, as <store>:<key>.
func (p Pref) ID() string {
	id := p.Store + ":" + p.Key
	return id
}

// SetBy names where Value comes from: the feature that owns the setting, or
// the layer that overrides it.
func (p Pref) SetBy() string {
	if p.Origin == "" {
		return p.Feature
	}
	return p.Origin
}

// Hook is an enabled feature's [hooks] and [check], with absolute paths; see
// manifest.Hooks and manifest.Check.
type Hook struct {
	Feature      string
	Apply        string // empty for none
	Teardown     string // empty for none
	Sudo         bool
	Timeout      time.Duration
	Check        string // empty for none
	CheckTimeout time.Duration
	// Env holds NAME=value for each of the feature's settings that names an
	// environment variable, so a hook sees what the generated env.sh exports.
	Env []string
}

// Selection is the features a plan covers.
type Selection struct {
	// Enabled lists the enabled features, in dependency order.
	Enabled []string
	// Held maps the enabled features to leave as they are to what each waits
	// for; see resolve.Result.Held.
	Held map[string]string
	// Installed holds the features the last apply recorded as installed. A
	// held feature among them keeps its part of the generated outputs; one
	// that was never installed has no part in them yet.
	Installed map[string]bool
}

// Plan is the desired state for one machine.
type Plan struct {
	// Enabled lists the enabled features, in dependency order.
	Enabled []string
	// Held maps the enabled features apply leaves as they are to what each
	// waits for. Their links, copies, stubs, LaunchAgents, app settings and
	// hooks are planned like any other feature's, so nothing else claims
	// them and nothing removes them; apply skips them.
	Held         map[string]string
	Links        []Link
	Copies       []Copy
	Generated    []File
	Stubs        []Stub
	LaunchAgents []LaunchAgent
	// Prefs lists the app settings to own, in feature order.
	Prefs []Pref
	// IgnoredPrefs lists the machine manifest's [prefs] overrides of settings
	// whose features are off here, which change nothing.
	IgnoredPrefs []IgnoredPref
	// OffAgents maps the labels of the LaunchAgents that features not
	// enabled here declare to their install paths. apply removes such a plist
	// it finds without a record of installing it: the retired installer's.
	OffAgents map[string]string
	// Retire lists old install paths to remove when they are still links into
	// the repository.
	Retire []string
	// Hooks lists the enabled features that have hooks or a check, in
	// feature order.
	Hooks []Hook
	// Untracked lists the files under the enabled features' link and copy
	// entries that git neither tracks nor ignores. Nothing installs one
	// until `git add` makes it part of the checkout.
	Untracked []string
}

// Build plans the selected features, in dependency order. values holds the
// resolved settings, by setting name; overrides are the [prefs] tables that
// replace the values the features' prefs files give, lowest precedence first.
func Build(features map[string]*manifest.Feature, selection Selection, values map[string]any,
	overrides []resolve.PrefLayer, env Env) (*Plan, error) {
	order := selection.Enabled
	p := &Plan{Enabled: slices.Clone(order), Held: maps.Clone(selection.Held)}
	owner := map[string]string{} // target -> feature, to catch two features claiming one file
	claim := func(target, feature string) error {
		prev, ok := owner[target]
		if ok {
			err := fmt.Errorf("%w: %s and %s both install %s", ErrPlan, prev, feature, target)
			return err
		}
		owner[target] = feature
		return nil
	}

	for _, id := range order {
		f := features[id]
		offered, rootErr := sourcesOf(f, env.Roots)
		if rootErr != nil {
			return nil, rootErr
		}
		for _, entry := range f.Provides.Link {
			files, untracked, err := offered.expand(entry)
			if err != nil {
				return nil, err
			}
			p.Untracked = append(p.Untracked, untracked...)
			var unless []string
			holders, ok := f.Provides.LinkUnlessExists[entry]
			if ok {
				if underLibrary(entry) {
					err = fmt.Errorf("%w: %s: link_unless_exists %s: files under Library/ are installed as copies on macOS, which it cannot hold", ErrPlan, id, entry)
					return nil, err
				}
				for _, path := range holders {
					unless = append(unless, homePath(path, env.Home))
				}
			}
			for _, rel := range files {
				target := filepath.Join(env.Home, rel)
				err = claim(target, id)
				if err != nil {
					return nil, err
				}
				source := filepath.Join(f.Dir, "home", rel)
				// macOS apps and `defaults` refuse to read or save a symlinked
				// preference file, so anything under ~/Library is a copy.
				if env.GOOS == "darwin" && underLibrary(rel) {
					p.Copies = append(p.Copies, Copy{Target: target, Source: source, Feature: id})
				} else {
					p.Links = append(p.Links, Link{Target: target, Source: source, Feature: id, UnlessExists: unless})
				}
			}
		}
		for _, rel := range slices.Sorted(maps.Keys(f.Provides.LinkGenerated)) {
			name := f.Provides.LinkGenerated[rel]
			names := generatedNames()
			if !slices.Contains(names, name) {
				err := fmt.Errorf("%w: %s: link_generated %s: %q is not a generated output (want one of %s)",
					ErrPlan, id, rel, name, strings.Join(generatedNames(), ", "))
				return nil, err
			}
			if env.GOOS == "darwin" && underLibrary(rel) {
				err := fmt.Errorf("%w: %s: link_generated %s: files under Library/ are installed as copies on macOS, and a generated output cannot be", ErrPlan, id, rel)
				return nil, err
			}
			target := filepath.Join(env.Home, filepath.FromSlash(rel))
			err := claim(target, id)
			if err != nil {
				return nil, err
			}
			p.Links = append(p.Links, Link{Target: target, Source: filepath.Join(env.GeneratedDir, name), Feature: id})
		}
		for _, entry := range f.Provides.Copy {
			files, untracked, err := offered.expand(entry)
			if err != nil {
				return nil, err
			}
			p.Untracked = append(p.Untracked, untracked...)
			for _, rel := range files {
				target := filepath.Join(env.Home, rel)
				err = claim(target, id)
				if err != nil {
					return nil, err
				}
				p.Copies = append(p.Copies, Copy{Target: target, Source: filepath.Join(f.Dir, "home", rel), Feature: id})
			}
		}
		for _, script := range f.Provides.Bin {
			source := filepath.Join(f.Dir, filepath.FromSlash(script))
			info, err := os.Stat(source)
			notFile := err != nil || !info.Mode().IsRegular()
			if notFile {
				err = fmt.Errorf("%w: %s: bin %s is not a file", ErrPlan, id, script)
				return nil, err
			}
			target := filepath.Join(env.Home, ".local", "bin", filepath.Base(source))
			err = claim(target, id)
			if err != nil {
				return nil, err
			}
			p.Links = append(p.Links, Link{Target: target, Source: source, Feature: id})
		}
		for _, s := range f.Provides.Stub {
			target := filepath.Join(env.Home, filepath.FromSlash(s.Path))
			err := claim(target, id)
			if err != nil {
				return nil, err
			}
			p.Stubs = append(p.Stubs, Stub{Path: target, Line: s.Line, Feature: id, Before: s.Before, KeepExisting: s.KeepExisting})
		}
		for _, a := range f.Provides.LaunchAgent {
			if env.GOOS != "darwin" {
				break
			}
			agent, err := launchAgent(f, a, env.Home)
			if err != nil {
				return nil, err
			}
			err = claim(agent.Target, id)
			if err != nil {
				return nil, err
			}
			p.LaunchAgents = append(p.LaunchAgents, agent)
		}
		for _, store := range slices.Sorted(maps.Keys(f.Provides.Prefs)) {
			source := filepath.Join(f.Dir, filepath.FromSlash(f.Provides.Prefs[store]))
			entries, err := prefs.ReadFile(source)
			if err != nil {
				err = fmt.Errorf("%w: %s: %w", ErrPlan, id, err)
				return nil, err
			}
			for _, e := range entries {
				err = prefs.CheckSetting(store, e.Key, e.Value)
				if err != nil {
					err = fmt.Errorf("%w: %s: %s:%d: %w", ErrPlan, id, source, e.Line, err)
					return nil, err
				}
				pref := Pref{Store: store, Key: e.Key, Value: e.Value, Feature: id, Shared: e.Value, File: source}
				err = claim(pref.ID(), id)
				if err != nil {
					return nil, err
				}
				p.Prefs = append(p.Prefs, pref)
			}
		}
		hook, ok, err := featureHook(f, values, env.Home)
		if err != nil {
			return nil, err
		}
		if ok {
			p.Hooks = append(p.Hooks, hook)
		}
	}

	err := overridePrefs(p, features, order, overrides)
	if err != nil {
		return nil, err
	}

	// Every feature's retired paths, enabled or not: an old link is a leftover
	// whichever way the feature is set now.
	ids := make([]string, 0, len(features))
	for id := range features {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		for _, rel := range features[id].Retire {
			target := filepath.Join(env.Home, filepath.FromSlash(rel))
			_, installed := owner[target]
			if !installed {
				p.Retire = append(p.Retire, target)
			}
		}
	}
	if env.GOOS == "darwin" {
		for _, id := range ids {
			if slices.Contains(order, id) {
				continue
			}
			for _, a := range features[id].Provides.LaunchAgent {
				if p.OffAgents == nil {
					p.OffAgents = map[string]string{}
				}
				p.OffAgents[a.Label()] = agentTarget(env.Home, a.Label())
			}
		}
	}

	// A held feature that was never installed has no part in the outputs yet.
	absent := map[string]bool{}
	for id := range selection.Held {
		if !selection.Installed[id] {
			absent[id] = true
		}
	}
	generated, err := generate(features, order, absent, values, env)
	if err != nil {
		return nil, err
	}
	p.Generated = generated
	return p, nil
}

// IgnoredPref is a machine manifest override of an app setting that only a
// feature off on this machine owns.
type IgnoredPref struct {
	ID      string // <store>:<key>
	Feature string // the feature that owns it
	File    string // the machine manifest
}

// overridePrefs applies the [prefs] tables over the values the features'
// prefs files give, in order, so the last layer that names a setting decides
// it. A table names only settings a feature owns. The machine manifest
// describes this machine, so it names one a feature enabled here owns. A
// profile is shared by machines that turn features on and off, so one it
// names may belong to a feature that is off here, and is then left out.
func overridePrefs(p *Plan, features map[string]*manifest.Feature, order []string, layers []resolve.PrefLayer) error {
	at := make(map[string]int, len(p.Prefs))
	for i, pr := range p.Prefs {
		at[pr.ID()] = i
	}
	var off map[string]string // setting -> owner off here; read the first time it is needed
	for _, layer := range layers {
		where := layer.File
		if where == "" {
			where = layer.Source
		}
		for _, id := range slices.Sorted(maps.Keys(layer.Values)) {
			value := layer.Values[id]
			store, key, err := prefs.ParseID(id)
			if err != nil {
				err = fmt.Errorf("%w: %s: [prefs]: %w", ErrPlan, where, err)
				return err
			}
			checkValueErr := prefs.CheckValue(value)
			if checkValueErr != nil {
				err = fmt.Errorf("%w: %s: [prefs] %q: %w", ErrPlan, where, id, checkValueErr)
				return err
			}
			checkSettingErr := prefs.CheckSetting(store, key, value)
			if checkSettingErr != nil {
				err = fmt.Errorf("%w: %s: [prefs] %q: %w", ErrPlan, where, id, checkSettingErr)
				return err
			}
			i, owned := at[id]
			if !owned {
				if off == nil {
					off, err = offPrefs(features, order)
					if err != nil {
						return err
					}
				}
				feature, ok := off[id]
				if !ok {
					err = fmt.Errorf("%w: %s: [prefs] %q: no feature owns this setting", ErrPlan, where, id)
					return err
				}
				// Its feature is off here. A profile is shared by machines
				// that turn features on and off, so only the machine's own
				// manifest is told.
				if layer.Source == "machine" {
					p.IgnoredPrefs = append(p.IgnoredPrefs, IgnoredPref{ID: id, Feature: feature, File: layer.File})
				}
				continue
			}
			p.Prefs[i].Value = value
			p.Prefs[i].Origin = layer.Source
			p.Prefs[i].File = layer.File
		}
	}
	return nil
}

// offPrefs maps the settings that features not planned here own to those
// features.
func offPrefs(features map[string]*manifest.Feature, order []string) (map[string]string, error) {
	owned := map[string]string{}
	for _, id := range slices.Sorted(maps.Keys(features)) {
		f := features[id]
		if slices.Contains(order, id) {
			continue
		}
		for store, file := range f.Provides.Prefs {
			entries, err := prefs.ReadFile(filepath.Join(f.Dir, filepath.FromSlash(file)))
			if err != nil {
				err = fmt.Errorf("%w: %s: %w", ErrPlan, id, err)
				return nil, err
			}
			for _, e := range entries {
				owned[store+":"+e.Key] = id
			}
		}
	}
	return owned, nil
}

// sources are the files one feature's root offers under the feature's home/.
type sources struct {
	feature *manifest.Feature
	files   *inventory.Files
	home    string // the feature's home/, slash-separated and relative to its root
}

// sourcesOf finds the root f installs files from. A feature that links and
// copies nothing needs none.
func sourcesOf(f *manifest.Feature, roots []Root) (sources, error) {
	offered := sources{feature: f}
	entries := len(f.Provides.Link) + len(f.Provides.Copy)
	if entries == 0 {
		return offered, nil
	}
	for _, root := range roots {
		rel, err := filepath.Rel(root.Dir, f.Dir)
		outside := err != nil || !filepath.IsLocal(rel)
		if outside {
			continue
		}
		offered.files = root.Files
		offered.home = path.Join(filepath.ToSlash(rel), "home")
		return offered, nil
	}
	err := fmt.Errorf("%w: %s: %s is in none of the roots the plan was given", ErrPlan, f.ID, f.Dir)
	return offered, err
}

// expand lists the files the root offers at <feature>/home/<entry>, relative
// to home/. A directory expands to every such file inside it, so no directory
// is ever linked. It also returns the paths of the files there that git
// neither tracks nor ignores, which are left out.
func (s sources) expand(entry string) (files, untracked []string, err error) {
	tracked, others := s.files.Under(path.Join(s.home, entry))
	for _, name := range others {
		untracked = append(untracked, filepath.Join(s.feature.Dir, "home", filepath.FromSlash(strings.TrimPrefix(name, s.home+"/"))))
	}
	if len(tracked) == 0 {
		_, err = os.Lstat(filepath.Join(s.feature.Dir, "home", filepath.FromSlash(entry)))
		if err == nil {
			err = errors.New("git tracks no file there; `git add` what it should install")
		}
		err = fmt.Errorf("%w: %s: %s: %w", ErrPlan, s.feature.ID, entry, err)
		return nil, nil, err
	}
	for _, name := range tracked {
		files = append(files, filepath.FromSlash(strings.TrimPrefix(name, s.home+"/")))
	}
	return files, untracked, nil
}

// launchAgent renders a feature's LaunchAgent template for home. The template
// must be a property list whose Label is its file name without .plist, which
// is also the installed file's name, so the two can never disagree.
func launchAgent(f *manifest.Feature, a manifest.LaunchAgent, home string) (LaunchAgent, error) {
	source := filepath.Join(f.Dir, filepath.FromSlash(a.Plist))
	template, err := os.ReadFile(source)
	if err != nil {
		err = fmt.Errorf("%w: %s: launch_agent: %w", ErrPlan, f.ID, err)
		return LaunchAgent{}, err
	}
	content := bytes.ReplaceAll(template, []byte("$HOME"), []byte(home))
	job, err := launchd.Read(content)
	if err != nil {
		err = fmt.Errorf("%w: %s: %s: %w", ErrPlan, f.ID, a.Plist, err)
		return LaunchAgent{}, err
	}
	label := a.Label()
	if job.Label != label {
		err = fmt.Errorf("%w: %s: %s has Label %q; name the file <Label>.plist", ErrPlan, f.ID, a.Plist, job.Label)
		return LaunchAgent{}, err
	}
	def, err := launchd.Definition(content)
	if err != nil {
		err = fmt.Errorf("%w: %s: %s: %w", ErrPlan, f.ID, a.Plist, err)
		return LaunchAgent{}, err
	}
	agent := LaunchAgent{Label: job.Label, Target: agentTarget(home, job.Label), Source: source, Content: content,
		Definition: def, Feature: f.ID, KeepAlive: job.KeepAlive}
	for _, path := range a.WhenExists {
		agent.WhenExists = append(agent.WhenExists, homePath(path, home))
	}
	for _, log := range []string{job.StandardOutPath, job.StandardErrorPath} {
		if log == "" {
			continue
		}
		dir := filepath.Dir(log)
		if strings.HasPrefix(dir, home+string(filepath.Separator)) && !slices.Contains(agent.LogDirs, dir) {
			agent.LogDirs = append(agent.LogDirs, dir)
		}
	}
	return agent, nil
}

func agentTarget(home, label string) string {
	target := filepath.Join(home, "Library", "LaunchAgents", label+".plist")
	return target
}

// homePath turns a manifest path that starts with ~/ into one under home;
// an absolute path stays as it is.
func homePath(path, home string) string {
	rest, ok := strings.CutPrefix(path, "~/")
	if ok {
		underHome := filepath.Join(home, filepath.FromSlash(rest))
		return underHome
	}
	return path
}

func underLibrary(rel string) bool {
	first, _, _ := strings.Cut(filepath.ToSlash(rel), "/")
	under := first == "Library"
	return under
}

// packageLine renders a Brewfile brew or cask entry. Homebrew refuses to load
// a formula or cask from a third-party tap until it is trusted. Naming one in
// full (user/repo/name) in a feature is that decision, so the entry trusts
// that one item, never its whole tap; `brew bundle` records it before it loads
// anything.
func packageLine(kind, name string, opts ...string) string {
	slashes := strings.Count(name, "/")
	if slashes == 2 {
		opts = append(opts, "trusted: true")
	}
	var line strings.Builder
	fmt.Fprintf(&line, "%s %q", kind, name)
	for _, o := range opts {
		line.WriteString(", ")
		line.WriteString(o)
	}
	rendered := line.String()
	return rendered
}

// generate renders the outputs shells and tools read, so no shell startup
// parses a manifest. Every output is written even when empty, so stubs and
// includes can load it unconditionally. The features in absent are checked
// like the others and left out of the outputs.
func generate(features map[string]*manifest.Feature, order []string, absent map[string]bool, values map[string]any, env Env) ([]File, error) {
	var brew bytes.Buffer
	brew.WriteString("# Generated by `dotfiles apply` from the enabled features; edits are replaced.\n")
	seen := map[string]bool{}
	entry := func(line, feature string) {
		if seen[line] || absent[feature] {
			return
		}
		seen[line] = true
		fmt.Fprintf(&brew, "%s # %s\n", line, feature)
	}
	for _, kind := range []string{"tap", "brew", "cask", "mas", "flatpak", "vscode", "go"} {
		for _, id := range order {
			pr := features[id].Provides
			switch kind {
			case "tap":
				for _, n := range pr.Tap {
					entry(fmt.Sprintf("tap %q", n), id)
				}
			case "brew":
				for _, n := range pr.Brew {
					var opts []string
					link, ok := pr.BrewLink[n]
					if ok {
						opts = append(opts, fmt.Sprintf("link: %t", link))
					}
					entry(packageLine("brew", n, opts...), id)
				}
			case "cask":
				if env.GOOS == "darwin" {
					for _, n := range pr.Cask {
						entry(packageLine("cask", n), id)
					}
				}
			case "mas":
				if env.GOOS == "darwin" {
					for _, app := range pr.Mas {
						entry(fmt.Sprintf("mas %q, id: %d", app.Name, app.ID), id)
					}
				}
			case "flatpak":
				if env.GOOS == "linux" {
					for _, n := range pr.Flatpak {
						entry(fmt.Sprintf("flatpak %q", n), id)
					}
				}
			case "vscode":
				for _, n := range pr.Vscode {
					entry(fmt.Sprintf("vscode %q", n), id)
				}
			case "go":
				for _, n := range pr.Go {
					entry(fmt.Sprintf("go %q", n), id)
				}
			}
		}
	}

	files := []File{{Path: filepath.Join(env.GeneratedDir, brewfileName), Content: brew.Bytes()}}
	for _, frag := range fragments() {
		var b bytes.Buffer
		b.WriteString(frag.header)
		for _, id := range order {
			name := frag.pick(features[id].Provides)
			if name == "" {
				continue
			}
			content, err := os.ReadFile(filepath.Join(features[id].Dir, filepath.FromSlash(name)))
			if err != nil {
				err = fmt.Errorf("%w: %s: %s: %w", ErrPlan, id, name, err)
				return nil, err
			}
			if absent[id] {
				continue
			}
			fmt.Fprintf(&b, frag.marker, id)
			b.Write(content)
			if len(content) > 0 && content[len(content)-1] != '\n' {
				b.WriteByte('\n')
			}
		}
		if frag.name == "env.sh" {
			writeExports(&b, features, order, absent, values)
		}
		files = append(files, File{Path: filepath.Join(env.GeneratedDir, frag.name), Content: b.Bytes()})
	}
	return files, nil
}

const brewfileName = "Brewfile"

// fragment is a generated output that joins one kind of feature fragment in
// feature order. Each fragment follows a marker naming its feature, in the
// output's own comment syntax.
type fragment struct {
	name, header string
	marker       string // a format taking the feature id
	pick         func(manifest.Provides) string
}

// fragments lists the generated outputs that join feature fragments.
func fragments() []fragment {
	outputs := []fragment{
		{"env.sh", "# Generated by `dotfiles apply`; POSIX sh, sourced by every shell and agent.\n", "\n# --- %s\n", func(p manifest.Provides) string { return p.Env }},
		{"zshrc.zsh", "# Generated by `dotfiles apply`; interactive zsh fragments.\n", "\n# --- %s\n", func(p manifest.Provides) string { return p.Zshrc }},
		{"gitconfig", "# Generated by `dotfiles apply`; included by ~/.config/git/config.\n", "\n# --- %s\n", func(p manifest.Provides) string { return p.Gitconfig }},
		{"ssh_config", "# Generated by `dotfiles apply`; included by ~/.ssh/config.\n", "\n# --- %s\n", func(p manifest.Provides) string { return p.SSHConfig }},
		{"AGENTS.md", "<!-- Generated by `dotfiles apply` from the enabled features' agent_rules files; edit those, since apply replaces this file. -->\n", "\n<!-- %s -->\n", func(p manifest.Provides) string { return p.AgentRules }},
	}
	return outputs
}

// generatedNames lists the outputs a feature's link_generated can name.
func generatedNames() []string {
	names := []string{brewfileName}
	for _, frag := range fragments() {
		names = append(names, frag.name)
	}
	return names
}

// featureHook plans f's hooks and check; false when it has neither.
func featureHook(f *manifest.Feature, values map[string]any, home string) (Hook, bool, error) {
	if f.Hooks.Apply == "" && f.Hooks.Teardown == "" && f.Check.Script == "" {
		return Hook{}, false, nil
	}
	h := Hook{Feature: f.ID, Sudo: f.Hooks.Sudo, Timeout: f.Hooks.RunTimeout(), CheckTimeout: f.Check.RunTimeout()}
	for _, script := range []struct {
		key, rel string
		dest     *string
	}{
		{"hooks.apply", f.Hooks.Apply, &h.Apply},
		{"hooks.teardown", f.Hooks.Teardown, &h.Teardown},
		{"check.script", f.Check.Script, &h.Check},
	} {
		if script.rel == "" {
			continue
		}
		path := filepath.Join(f.Dir, filepath.FromSlash(script.rel))
		info, err := os.Stat(path)
		notExecutable := err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0o100 == 0
		if notExecutable {
			err = fmt.Errorf("%w: %s: %s %s is not an executable file", ErrPlan, f.ID, script.key, script.rel)
			return Hook{}, false, err
		}
		*script.dest = path
	}
	for _, e := range exportedSettings(f, values) {
		value := e.value
		if e.homeRelative {
			value = filepath.Join(home, value)
		}
		h.Env = append(h.Env, e.env+"="+value)
	}
	sort.Strings(h.Env)
	return h, true, nil
}

// exported is a setting value a feature exports under an environment name.
type exported struct {
	setting, env, value string
	// homeRelative marks a path value given as ~/<value>.
	homeRelative bool
}

// exportedSettings lists f's settings that name an environment variable and
// have a value.
func exportedSettings(f *manifest.Feature, values map[string]any) []exported {
	var out []exported
	for name, s := range f.Settings {
		v, ok := values[name]
		if s.Env == "" || !ok {
			continue
		}
		e := exported{setting: name, env: s.Env, value: fmt.Sprint(v)}
		text, isString := v.(string)
		if isString && s.Type == "path" && strings.HasPrefix(text, "~/") {
			e.value, e.homeRelative = strings.TrimPrefix(text, "~/"), true
		}
		out = append(out, e)
	}
	return out
}

// writeExports appends an export for every setting of an enabled feature not
// in absent that declares an environment name and has a value, unless the
// variable is already set. A path starting with ~/ is written relative to
// $HOME, so the file stays valid for any user.
func writeExports(b *bytes.Buffer, features map[string]*manifest.Feature, order []string, absent map[string]bool, values map[string]any) {
	var lines []string
	for _, id := range order {
		if absent[id] {
			continue
		}
		for _, e := range exportedSettings(features[id], values) {
			rendered := shellQuote(e.value)
			if e.homeRelative {
				rendered = `"$HOME"/` + rendered
			}
			// A value the shell inherited wins, as a variable set by hand would.
			lines = append(lines, fmt.Sprintf(`[ -n "${%[1]s:-}" ] || %[1]s=%[2]s; export %[1]s # %[3]s`, e.env, rendered, e.setting))
		}
	}
	if len(lines) == 0 {
		return
	}
	sort.Strings(lines)
	b.WriteString("\n# --- settings\n")
	for _, l := range lines {
		b.WriteString(l + "\n")
	}
}

// shellQuote quotes s for POSIX sh.
func shellQuote(s string) string {
	quoted := "'" + strings.ReplaceAll(s, "'", `'\''`) + "'"
	return quoted
}
