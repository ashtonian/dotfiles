// Package manifest reads the feature, profile and machine manifests that
// describe what each machine should have. See docs/MACHINE-FEATURES.md.
package manifest

import (
	"errors"
	"fmt"
	"maps"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/BurntSushi/toml"

	"github.com/ashtonian/dotfiles/internal/prefs"
)

// Platforms lists the platforms a feature can declare; the values match
// runtime.GOOS.
func Platforms() []string {
	platforms := []string{"darwin", "linux", "windows"}
	return platforms
}

// SettingTypes lists the value types a feature setting can declare.
func SettingTypes() []string {
	types := []string{"bool", "int", "string", "path", "secret"}
	return types
}

var (
	idPattern = regexp.MustCompile(`^[a-z0-9]+(?:[.-][a-z0-9]+)*$`)
	// An overlay's name is the first word of every ID in it, so it has no dot.
	overlayPattern = regexp.MustCompile(`^[a-z0-9]+(?:-[a-z0-9]+)*$`)
	// Package names end up inside generated Ruby (the Brewfile), so only the
	// characters real formula, cask, tap and flatpak names use are allowed.
	packagePattern = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9@._+/-]*$`)
	// rubyInterpolation matches what Ruby expands inside a double-quoted string.
	rubyInterpolation = regexp.MustCompile(`#[{$@]`)
	envPattern        = regexp.MustCompile(`^[A-Z_][A-Z0-9_]*$`)
	settingPattern    = regexp.MustCompile(`^[a-z0-9_]+(?:\.[a-z0-9_]+)*$`)
	keywordPattern    = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]*$`)

	// ErrInvalid wraps every validation failure, so callers can tell a bad
	// manifest from an I/O error.
	ErrInvalid = errors.New("invalid manifest")
	// ErrNoMachine means this machine has no manifest yet. Without one no
	// profile applies, so apply would remove everything the profiles install;
	// callers refuse to run instead.
	ErrNoMachine = errors.New("no machine manifest")
	// ErrNoOverlay means the machine manifest lists an overlay that is not
	// cloned. Applying without it would remove what its features install.
	ErrNoOverlay = errors.New("overlay not cloned")
)

// Root is a tree of features and profiles: the dotfiles repository, or an
// overlay, which is one context's private checkout (personal work, or one
// client). Each feature ID and profile name belongs to the root its first
// word names: an overlay's all start with the overlay's name, and the
// repository's never start with an overlay's. So every ID says which context
// it comes from, and no root can shadow another's.
type Root struct {
	Dir     string
	Overlay string // the overlay's name; empty for the dotfiles repository
}

// Feature is one toggleable capability: features/<id>/feature.toml plus the
// files beside it.
type Feature struct {
	ID          string             `toml:"id"`
	Description string             `toml:"description"`
	Category    string             `toml:"category"`
	Platforms   []string           `toml:"platforms"`
	Default     bool               `toml:"default"`
	Requires    []string           `toml:"requires"`
	Conflicts   []string           `toml:"conflicts"`
	Provides    Provides           `toml:"provides"`
	Settings    map[string]Setting `toml:"settings"`
	// Retire lists paths under $HOME this feature used to install by another
	// means, such as a stow link. apply removes each one that is still a link
	// into the repository and that no feature installs now.
	Retire []string `toml:"retire"`
	// Hooks and Check cover state no provides type can: what a script
	// converges, or a setup step the owner runs once.
	Hooks Hooks `toml:"hooks"`
	Check Check `toml:"check"`

	// Dir is the absolute directory holding feature.toml.
	Dir string `toml:"-"`
}

// Provides lists what a feature installs. Paths are relative to the
// feature's directory; Link and Copy paths are relative to its home/ tree.
type Provides struct {
	Tap  []string `toml:"tap"`
	Brew []string `toml:"brew"`
	// BrewLink sets a formula's `link:` option, by formula name.
	BrewLink  map[string]bool `toml:"brew_link"`
	Cask      []string        `toml:"cask"`
	Mas       []MasApp        `toml:"mas"`
	Flatpak   []string        `toml:"flatpak"`
	Vscode    []string        `toml:"vscode"`     // editor extension ids
	Go        []string        `toml:"go"`         // go install packages
	Env       string          `toml:"env"`        // POSIX fragment for every shell and agent
	Zshrc     string          `toml:"zshrc"`      // interactive zsh fragment
	Gitconfig string          `toml:"gitconfig"`  // git config fragment
	SSHConfig string          `toml:"ssh_config"` // ssh config fragment
	Bin       []string        `toml:"bin"`        // scripts linked into ~/.local/bin
	Link      []string        `toml:"link"`       // files under home/, linked one by one
	Copy      []string        `toml:"copy"`       // files under home/, installed as managed copies
	Stub      []Stub          `toml:"stub"`       // local entry points created once, never overwritten
	// LinkUnlessExists holds links back: for an entry of Link, paths
	// (absolute or starting with ~/) whose presence means something else owns
	// the link's place. While any exists, apply neither makes nor replaces the
	// entry's links.
	LinkUnlessExists map[string][]string `toml:"link_unless_exists"`
	// AgentRules is a Markdown fragment of the rules coding agents follow;
	// generated/AGENTS.md joins the enabled ones in feature order.
	AgentRules string `toml:"agent_rules"`
	// LinkGenerated links paths under $HOME to generated outputs, by output
	// name, for a tool that reads one fixed file and has no include.
	LinkGenerated map[string]string `toml:"link_generated"`
	// Prefs maps a store from prefs.Stores to a file of the settings this
	// feature owns in that app, set key by key; see package prefs.
	Prefs map[string]string `toml:"prefs"`
	// LaunchAgent lists launchd jobs for the user's GUI session. They are
	// installed on macOS only; elsewhere the rest of the feature applies.
	LaunchAgent []LaunchAgent `toml:"launch_agent"`
}

// Hooks are a feature's own scripts, relative to its directory. apply runs
// Apply while the feature's check reports anything but ok, and Teardown once
// the feature is no longer enabled.
type Hooks struct {
	// Apply converges what the check reports on. It needs a check, which
	// decides whether it runs and confirms that it worked.
	Apply string `toml:"apply"`
	// Teardown reverses Apply, and removes what the feature's setup step
	// left (an enrollment, local credentials). apply keeps a copy of it while
	// the feature is enabled and runs that copy once the feature is not, even
	// after the feature is deleted from the repository; so it may use the
	// repository's shared scripts (DOTFILES_DIR), but never the feature's own
	// files. It must be safe to run twice.
	Teardown string `toml:"teardown"`
	// Sudo marks hooks that need administrator rights, which they take with
	// sudo themselves. They run only from `dotfiles apply --sudo`, with the
	// owner's terminal; an unattended run reports them as problems.
	Sudo bool `toml:"sudo"`
	// Timeout bounds one hook run, as a Go duration; DefaultHookTimeout when
	// empty.
	Timeout string `toml:"timeout"`
}

// Check is a script, relative to the feature's directory, that reports the
// feature's own state without changing anything. It prints one JSON object,
// {"state": "ok|pending|drift|missing|error", "detail": "..."}, and exits 0.
// pending means the state is in place and takes effect after a restart, which
// the detail names: apply runs no hook for it and lists it as waiting.
type Check struct {
	Script string `toml:"script"`
	// Timeout bounds one run, as a Go duration; DefaultCheckTimeout when empty.
	Timeout string `toml:"timeout"`
}

// Hook and check run bounds. A sudo hook waits for its password prompt
// within its timeout.
const (
	DefaultHookTimeout  = 5 * time.Minute
	DefaultCheckTimeout = 10 * time.Second
	maxHookTimeout      = time.Hour
	maxCheckTimeout     = 2 * time.Minute
)

// RunTimeout is Timeout as a duration; validateFeature has checked it.
func (h Hooks) RunTimeout() time.Duration {
	runTimeout := durationOr(h.Timeout, DefaultHookTimeout)
	return runTimeout
}

// RunTimeout is Timeout as a duration; validateFeature has checked it.
func (c Check) RunTimeout() time.Duration {
	runTimeout := durationOr(c.Timeout, DefaultCheckTimeout)
	return runTimeout
}

func durationOr(s string, def time.Duration) time.Duration {
	d, err := time.ParseDuration(s)
	if err == nil && s != "" {
		return d
	}
	return def
}

// LaunchAgent is a launchd job that apply installs into ~/Library/LaunchAgents
// and loads. Its plist is a template: every $HOME in it becomes the home
// directory. The template is named <Label>.plist, and so is the installed file.
type LaunchAgent struct {
	Plist string `toml:"plist"` // relative to the feature's directory
	// WhenExists lists paths, absolute or starting with ~/, that must all
	// exist before the agent is installed: the program it runs, or a file a
	// person creates during setup. Until then apply leaves the agent out, and
	// removes it if it had installed it.
	WhenExists []string `toml:"when_exists"`
}

// Label is the launchd label the template's file name declares.
func (a LaunchAgent) Label() string {
	label := strings.TrimSuffix(path.Base(a.Plist), ".plist")
	return label
}

// MasApp is a Mac App Store app.
type MasApp struct {
	Name string `toml:"name"`
	ID   int64  `toml:"id"`
}

// checkMasApp keeps an App Store entry to a name the Brewfile holds as a
// plain string: the Brewfile is Ruby, and writes the name in double quotes.
func checkMasApp(app MasApp) error {
	if app.Name == "" || app.ID <= 0 {
		err := errors.New("mas entries need a name and a positive id")
		return err
	}
	if strings.ContainsAny(app.Name, "\"\\\n") {
		err := fmt.Errorf("mas name %q cannot hold a quote, a backslash or a line break", app.Name)
		return err
	}
	expanded := rubyInterpolation.FindString(app.Name)
	if expanded != "" {
		err := fmt.Errorf("mas name %q holds %s, which the Brewfile would run as Ruby", app.Name, expanded)
		return err
	}
	return nil
}

// Stub is a local file that tools may append to, created with one line that
// loads the tracked configuration. The repository never edits it again.
type Stub struct {
	Path string `toml:"path"` // relative to $HOME
	Line string `toml:"line"`
	// Before lists keywords the line must precede in an existing file, such as
	// ssh_config's Host and Match: an Include after the first Host line
	// applies only inside that block.
	Before []string `toml:"before"`
	// KeepExisting leaves an existing file as it is; the line is written only
	// when apply creates the file. For an entry point that needs nothing from
	// the line, such as ~/.gitconfig, which git reads after the shared config.
	KeepExisting bool `toml:"keep_existing"`
}

// Setting declares a typed configuration value. Names are global across
// features, such as "paths.playwright_browsers".
type Setting struct {
	Type     string `toml:"type"`
	Default  any    `toml:"default"`
	Required bool   `toml:"required"`
	Doc      string `toml:"doc"`
	// Env exports the resolved value under this name in the generated env.sh.
	// Secrets cannot be exported.
	Env string `toml:"env"`
	// Values, for a string setting, are the only values it may take, so a
	// typo fails resolve instead of the script that reads the setting.
	Values []string `toml:"values"`
}

// Check validates a value for this setting: its type, then Values.
func (s Setting) Check(v any) error {
	err := CheckValue(s.Type, v)
	if err != nil {
		return err
	}
	if len(s.Values) > 0 && !slices.Contains(s.Values, v.(string)) {
		err = fmt.Errorf("want one of %s, got %q", strings.Join(s.Values, ", "), v)
		return err
	}
	return nil
}

// Profile is a named set of feature decisions, setting values and app
// setting overrides.
type Profile struct {
	Name     string         `toml:"-"`
	Path     string         `toml:"-"` // the file it was read from
	Features Selection      `toml:"features"`
	Settings map[string]any `toml:"settings"`
	// Prefs overrides app settings that enabled features own, keyed
	// <store>:<key> as `dotfiles adopt` names them.
	Prefs map[string]any `toml:"prefs"`
}

// Selection turns features on or off.
type Selection struct {
	Enable  []string `toml:"enable"`
	Disable []string `toml:"disable"`
}

// Machine is this machine's untracked manifest: the overlays of the contexts
// it belongs to, its profiles in order, then single-feature, setting and app
// setting overrides.
type Machine struct {
	Path     string         `toml:"-"` // the file it was read from
	Overlays []string       `toml:"overlays"`
	Profiles []string       `toml:"profiles"`
	Features Selection      `toml:"features"`
	Settings map[string]any `toml:"settings"`
	Prefs    map[string]any `toml:"prefs"` // as Profile.Prefs
}

// Supports reports whether the feature runs on goos. No platforms means all.
func (f *Feature) Supports(goos string) bool {
	supports := len(f.Platforms) == 0 || slices.Contains(f.Platforms, goos)
	return supports
}

// checkOverlayNames rejects an overlay name that is not one lowercase word
// group, or that is listed twice.
func checkOverlayNames(names []string) error {
	seen := map[string]bool{}
	for _, name := range names {
		if !overlayPattern.MatchString(name) {
			err := fmt.Errorf("%w: overlay name %q must be lowercase words joined by '-'", ErrInvalid, name)
			return err
		}
		if seen[name] {
			err := fmt.Errorf("%w: overlay %s is listed twice", ErrInvalid, name)
			return err
		}
		seen[name] = true
	}
	return nil
}

// OverlayRoots returns the roots of the overlays named, each the directory
// of that name under dir. An overlay that is not a directory there is
// ErrNoOverlay.
func OverlayRoots(dir string, names []string) ([]Root, error) {
	checkOverlayNamesErr := checkOverlayNames(names)
	if checkOverlayNamesErr != nil {
		return nil, checkOverlayNamesErr
	}
	roots := make([]Root, 0, len(names))
	for _, name := range names {
		root := Root{Dir: filepath.Join(dir, name), Overlay: name}
		info, err := os.Stat(root.Dir)
		if errors.Is(err, os.ErrNotExist) || (err == nil && !info.IsDir()) {
			err = fmt.Errorf("%w: %s is not at %s; clone its repository there, or remove it from machine.toml", ErrNoOverlay, name, root.Dir)
			return nil, err
		}
		if err != nil {
			err = fmt.Errorf("overlay %s: %w", name, err)
			return nil, err
		}
		roots = append(roots, root)
	}
	return roots, nil
}

// overlayOwners returns the set of the roots' overlay names.
func overlayOwners(roots []Root) (map[string]bool, error) {
	var names []string
	for _, r := range roots {
		if r.Overlay != "" {
			names = append(names, r.Overlay)
		}
	}
	err := checkOverlayNames(names)
	if err != nil {
		return nil, err
	}
	owners := make(map[string]bool, len(names))
	for _, name := range names {
		owners[name] = true
	}
	return owners, nil
}

// checkOwner reports a feature ID or profile name that is in the wrong root:
// an overlay's must start with the overlay's name, and the repository's must
// not start with any overlay's.
func checkOwner(kind, name string, root Root, overlays map[string]bool) error {
	first, _, _ := strings.Cut(name, ".")
	switch {
	case root.Overlay != "" && first != root.Overlay:
		err := fmt.Errorf("%s %q is in overlay %s, so its name must be %q or start with %q", kind, name, root.Overlay, root.Overlay, root.Overlay+".")
		return err
	case root.Overlay == "" && overlays[first]:
		err := fmt.Errorf("%s %q in the repository starts with the name of overlay %s; rename one of them", kind, name, first)
		return err
	}
	return nil
}

// LoadFeatures reads features/*/feature.toml under each root, keyed by ID.
func LoadFeatures(roots ...Root) (map[string]*Feature, error) {
	overlays, err := overlayOwners(roots)
	if err != nil {
		return nil, err
	}
	var paths []string
	rootOf := map[string]Root{}
	for _, root := range roots {
		found, err := filepath.Glob(filepath.Join(root.Dir, "features", "*", "feature.toml"))
		if err != nil {
			err = fmt.Errorf("list features in %s: %w", root.Dir, err)
			return nil, err
		}
		for _, path := range found {
			rootOf[path] = root
		}
		paths = append(paths, found...)
	}
	features := make(map[string]*Feature, len(paths))
	settingOwner := map[string]string{}
	agentOwner := map[string]string{}
	for _, path := range paths {
		var f Feature
		decodeStrictErr := decodeStrict(path, &f, settingDefault)
		if decodeStrictErr != nil {
			return nil, decodeStrictErr
		}
		f.Dir = filepath.Dir(path)
		validateFeatureErr := validateFeature(&f, filepath.Base(f.Dir))
		if validateFeatureErr != nil {
			invalidErr := fmt.Errorf("%w: %s: %w", ErrInvalid, path, validateFeatureErr)
			return nil, invalidErr
		}
		checkOwnerErr := checkOwner("feature", f.ID, rootOf[path], overlays)
		if checkOwnerErr != nil {
			invalidErr := fmt.Errorf("%w: %s: %w", ErrInvalid, path, checkOwnerErr)
			return nil, invalidErr
		}
		for name := range f.Settings {
			owner, taken := settingOwner[name]
			if taken {
				invalidErr := fmt.Errorf("%w: setting %q is declared by both %s and %s", ErrInvalid, name, owner, f.ID)
				return nil, invalidErr
			}
			settingOwner[name] = f.ID
		}
		for _, a := range f.Provides.LaunchAgent {
			owner, taken := agentOwner[a.Label()]
			if taken {
				invalidErr := fmt.Errorf("%w: LaunchAgent %s is declared by both %s and %s", ErrInvalid, a.Label(), owner, f.ID)
				return nil, invalidErr
			}
			agentOwner[a.Label()] = f.ID
		}
		features[f.ID] = &f
	}
	return features, nil
}

// LoadProfiles reads profiles/*.toml under each root, keyed by file name.
func LoadProfiles(roots ...Root) (map[string]*Profile, error) {
	overlays, err := overlayOwners(roots)
	if err != nil {
		return nil, err
	}
	profiles := map[string]*Profile{}
	for _, root := range roots {
		paths, err := filepath.Glob(filepath.Join(root.Dir, "profiles", "*.toml"))
		if err != nil {
			err = fmt.Errorf("list profiles in %s: %w", root.Dir, err)
			return nil, err
		}
		for _, path := range paths {
			var p Profile
			err = decodeStrict(path, &p, overrideValue)
			if err != nil {
				return nil, err
			}
			p.Name = strings.TrimSuffix(filepath.Base(path), ".toml")
			p.Path = path
			if !idPattern.MatchString(p.Name) {
				err = fmt.Errorf("%w: %s: profile name %q must be lowercase words joined by '-' or '.'", ErrInvalid, path, p.Name)
				return nil, err
			}
			err = checkOwner("profile", p.Name, root, overlays)
			if err != nil {
				err = fmt.Errorf("%w: %s: %w", ErrInvalid, path, err)
				return nil, err
			}
			profiles[p.Name] = &p
		}
	}
	return profiles, nil
}

// LoadMachine reads the machine manifest. A missing file is ErrNoMachine.
func LoadMachine(path string) (*Machine, error) {
	var m Machine
	err := decodeStrict(path, &m, overrideValue)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			err = fmt.Errorf("%w at %s", ErrNoMachine, path)
			return nil, err
		}
		return nil, err
	}
	m.Path = path
	err = checkOverlayNames(m.Overlays)
	if err != nil {
		err = fmt.Errorf("%s: %w", path, err)
		return nil, err
	}
	machine := &m
	return machine, nil
}

// MachineFile renders a new machine manifest that lists overlays and
// profiles. Their names are validated before this is called, so they need no
// escaping.
func MachineFile(overlays, profiles []string) []byte {
	var b strings.Builder
	b.WriteString("# This machine's overlays, profiles, feature overrides and setting overrides.\n")
	b.WriteString("# Written by `dotfiles init`; see docs/MACHINE-FEATURES.md.\n")
	if len(overlays) > 0 {
		b.WriteString("overlays = ")
		writeList(&b, overlays)
	}
	b.WriteString("profiles = ")
	writeList(&b, profiles)
	machineFile := []byte(b.String())
	return machineFile
}

func writeList(b *strings.Builder, items []string) {
	b.WriteString("[")
	for i, item := range items {
		if i > 0 {
			b.WriteString(", ")
		}
		fmt.Fprintf(b, "%q", item)
	}
	b.WriteString("]\n")
}

// Setting and app setting values decode into `any`, and the decoder reports
// the keys inside such a value (a secret's { secret = "op://..." }, an inline
// table a Claude setting takes) as undecoded; CheckValue and package prefs
// validate those values instead.
func overrideValue(k toml.Key) bool {
	isValue := len(k) >= 3 && (k[0] == "settings" || k[0] == "prefs")
	return isValue
}
func settingDefault(k toml.Key) bool {
	isDefault := len(k) >= 4 && k[0] == "settings" && k[2] == "default"
	return isDefault
}

func decodeStrict(path string, v any, freeform func(toml.Key) bool) error {
	md, err := toml.DecodeFile(path, v)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return err
		}
		err = fmt.Errorf("%w: %s: %w", ErrInvalid, path, err)
		return err
	}
	var keys []string
	for _, k := range md.Undecoded() {
		if !freeform(k) {
			keys = append(keys, k.String())
		}
	}
	if len(keys) > 0 {
		sort.Strings(keys)
		err = fmt.Errorf("%w: %s: unknown keys: %s", ErrInvalid, path, strings.Join(keys, ", "))
		return err
	}
	return nil
}

func validateFeature(f *Feature, dirName string) error {
	if !idPattern.MatchString(f.ID) {
		err := fmt.Errorf("id %q must be lowercase words joined by '-' or '.'", f.ID)
		return err
	}
	if f.ID != dirName {
		err := fmt.Errorf("id %q must match its directory name %q", f.ID, dirName)
		return err
	}
	for _, p := range f.Platforms {
		platforms := Platforms()
		if !slices.Contains(platforms, p) {
			err := fmt.Errorf("unknown platform %q (want one of %s)", p, strings.Join(platforms, ", "))
			return err
		}
	}
	for _, id := range append(slices.Clone(f.Requires), f.Conflicts...) {
		if !idPattern.MatchString(id) {
			err := fmt.Errorf("feature reference %q is not a valid id", id)
			return err
		}
	}
	var paths []string
	for _, p := range []string{f.Provides.Env, f.Provides.Zshrc, f.Provides.Gitconfig, f.Provides.SSHConfig, f.Provides.AgentRules} {
		if p != "" {
			paths = append(paths, p)
		}
	}
	paths = append(paths, f.Provides.Bin...)
	for _, p := range paths {
		err := checkRelative(p)
		if err != nil {
			return err
		}
	}
	for _, p := range append(slices.Clone(f.Provides.Link), f.Provides.Copy...) {
		err := checkRelative(p)
		if err != nil {
			return err
		}
	}
	for entry, paths := range f.Provides.LinkUnlessExists {
		if !slices.Contains(f.Provides.Link, entry) {
			err := fmt.Errorf("link_unless_exists names %q, which is not in link", entry)
			return err
		}
		if len(paths) == 0 {
			err := fmt.Errorf("link_unless_exists %s: list the paths that hold it", entry)
			return err
		}
		for _, w := range paths {
			if !strings.HasPrefix(w, "/") && !strings.HasPrefix(w, "~/") {
				err := fmt.Errorf("link_unless_exists %s: %q must be absolute or start with ~/", entry, w)
				return err
			}
		}
	}
	for _, target := range slices.Sorted(maps.Keys(f.Provides.LinkGenerated)) {
		err := checkRelative(target)
		if err != nil {
			return err
		}
		name := f.Provides.LinkGenerated[target]
		if name == "" || strings.ContainsAny(name, `/\`) {
			err = fmt.Errorf("link_generated %s: %q must name a generated output", target, name)
			return err
		}
	}
	for _, store := range slices.Sorted(maps.Keys(f.Provides.Prefs)) {
		stores := prefs.Stores()
		if !slices.Contains(stores, store) {
			err := fmt.Errorf("prefs names unknown store %q (want one of %s)", store, strings.Join(stores, ", "))
			return err
		}
		err := checkRelative(f.Provides.Prefs[store])
		if err != nil {
			return err
		}
	}
	for _, s := range f.Provides.Stub {
		err := checkRelative(s.Path)
		if err != nil {
			return err
		}
		if s.Line == "" || strings.ContainsAny(s.Line, "\n\r") {
			err = fmt.Errorf("stub %s needs exactly one line", s.Path)
			return err
		}
		for _, k := range s.Before {
			if !keywordPattern.MatchString(k) {
				err = fmt.Errorf("stub %s: before keyword %q must be one word", s.Path, k)
				return err
			}
		}
	}
	for _, p := range f.Retire {
		err := checkRelative(p)
		if err != nil {
			return err
		}
	}
	for _, a := range f.Provides.LaunchAgent {
		err := checkRelative(a.Plist)
		if err != nil {
			return err
		}
		if !strings.HasSuffix(a.Plist, ".plist") {
			err = fmt.Errorf("launch_agent %q must be a .plist file named for its Label", a.Plist)
			return err
		}
		for _, w := range a.WhenExists {
			if !strings.HasPrefix(w, "/") && !strings.HasPrefix(w, "~/") {
				err = fmt.Errorf("launch_agent %s: when_exists %q must be absolute or start with ~/", a.Plist, w)
				return err
			}
		}
	}
	err := validateHooks(f.Hooks, f.Check)
	if err != nil {
		return err
	}
	for _, list := range [][]string{f.Provides.Tap, f.Provides.Brew, f.Provides.Cask, f.Provides.Flatpak, f.Provides.Vscode, f.Provides.Go} {
		for _, name := range list {
			if !packagePattern.MatchString(name) {
				err = fmt.Errorf("package name %q has characters a package name cannot", name)
				return err
			}
		}
	}
	for name := range f.Provides.BrewLink {
		if !slices.Contains(f.Provides.Brew, name) {
			err = fmt.Errorf("brew_link names %q, which is not in brew", name)
			return err
		}
	}
	for _, app := range f.Provides.Mas {
		err = checkMasApp(app)
		if err != nil {
			return err
		}
	}
	for name, s := range f.Settings {
		if !settingPattern.MatchString(name) {
			err = fmt.Errorf("setting name %q must be dotted lowercase words", name)
			return err
		}
		types := SettingTypes()
		if !slices.Contains(types, s.Type) {
			err = fmt.Errorf("setting %q has unknown type %q (want one of %s)", name, s.Type, strings.Join(types, ", "))
			return err
		}
		if len(s.Values) > 0 && s.Type != "string" {
			err = fmt.Errorf("setting %q lists values, which only a string setting can", name)
			return err
		}
		for i, v := range s.Values {
			if v == "" || slices.Contains(s.Values[:i], v) {
				err = fmt.Errorf("setting %q values must be distinct and not empty", name)
				return err
			}
		}
		if s.Default != nil {
			err = s.Check(s.Default)
			if err != nil {
				err = fmt.Errorf("setting %q default: %w", name, err)
				return err
			}
		}
		if s.Env != "" {
			if !envPattern.MatchString(s.Env) {
				err = fmt.Errorf("setting %q exports %q, which is not an environment variable name", name, s.Env)
				return err
			}
			if s.Type == "secret" {
				err = fmt.Errorf("setting %q is a secret, so it cannot be exported to the environment", name)
				return err
			}
		}
	}
	return nil
}

func validateHooks(h Hooks, c Check) error {
	for _, script := range []struct{ key, path string }{
		{"hooks.apply", h.Apply}, {"hooks.teardown", h.Teardown}, {"check.script", c.Script},
	} {
		if script.path == "" {
			continue
		}
		err := checkRelative(script.path)
		if err != nil {
			err = fmt.Errorf("%s: %w", script.key, err)
			return err
		}
	}
	if h.Apply != "" && c.Script == "" {
		err := errors.New("hooks.apply needs a check.script, which decides when it runs and confirms it worked")
		return err
	}
	if h.Sudo && h.Apply == "" && h.Teardown == "" {
		err := errors.New("hooks.sudo marks the apply and teardown hooks, and there are none")
		return err
	}
	if h.Timeout != "" && h.Apply == "" && h.Teardown == "" {
		err := errors.New("hooks.timeout bounds the apply and teardown hooks, and there are none")
		return err
	}
	if c.Timeout != "" && c.Script == "" {
		err := errors.New("check.timeout needs a check.script")
		return err
	}
	err := checkTimeout("hooks.timeout", h.Timeout, maxHookTimeout)
	if err != nil {
		return err
	}
	err = checkTimeout("check.timeout", c.Timeout, maxCheckTimeout)
	return err
}

func checkTimeout(key, s string, max time.Duration) error {
	if s == "" {
		return nil
	}
	d, err := time.ParseDuration(s)
	if err != nil || d <= 0 || d > max {
		err = fmt.Errorf("%s %q must be a duration above 0 and at most %s", key, s, max)
		return err
	}
	return nil
}

// checkRelative rejects absolute paths and paths that leave their base.
func checkRelative(p string) error {
	if p == "" || filepath.IsAbs(p) || strings.HasPrefix(p, "/") {
		err := fmt.Errorf("path %q must be relative", p)
		return err
	}
	clean := filepath.Clean(filepath.FromSlash(p))
	if clean == ".." || strings.HasPrefix(clean, ".."+string(filepath.Separator)) {
		err := fmt.Errorf("path %q leaves the feature directory", p)
		return err
	}
	return nil
}

// CheckValue validates a setting value against its declared type. A secret is
// a table holding only an op:// reference; the value itself never appears in
// a manifest.
func CheckValue(typ string, v any) error {
	switch typ {
	case "bool":
		_, ok := v.(bool)
		if !ok {
			err := fmt.Errorf("want a boolean, got %T", v)
			return err
		}
	case "int":
		_, ok := v.(int64)
		if !ok {
			err := fmt.Errorf("want an integer, got %T", v)
			return err
		}
	case "string", "path":
		_, ok := v.(string)
		if !ok {
			err := fmt.Errorf("want a string, got %T", v)
			return err
		}
	case "secret":
		table, ok := v.(map[string]any)
		ref, isString := table["secret"].(string)
		if !ok || len(table) != 1 || !isString || !strings.HasPrefix(ref, "op://") {
			err := errors.New(`want { secret = "op://vault/item/field" }, never a value`)
			return err
		}
	default:
		err := fmt.Errorf("unknown type %q", typ)
		return err
	}
	return nil
}
