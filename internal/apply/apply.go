// Package apply converges a machine on a plan: it makes the planned links,
// managed copies, generated outputs, stubs and LaunchAgents, sets the planned
// app settings, and removes what an earlier run installed for features that
// are no longer enabled. It never overwrites a file it did not create, except
// a LaunchAgent plist at a label a feature declares, which the retired
// LaunchAgent installer wrote.
package apply

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"github.com/ashtonian/dotfiles/internal/atomicfile"
	"github.com/ashtonian/dotfiles/internal/launchd"
	"github.com/ashtonian/dotfiles/internal/plan"
)

// Root is a checkout the plan installs from: the dotfiles repository or an
// overlay. Links into it are apply's own, including stow's old ones.
type Root struct {
	Dir string
	// Tracked reports whether a path relative to Dir is tracked by git.
	// Unfolding moves only untracked files home: moving a tracked one would
	// delete it from the checkout on the next sync.
	Tracked func(rel string) bool
}

// Env is the machine apply works on.
type Env struct {
	Home  string
	Roots []Root
	// StowTree is the retired stow tree inside the repository, laid out as
	// <package>/<path under $HOME>. Files still in it after the migration are
	// untracked files a tool wrote, or that an older sync linked one by one;
	// apply moves each one that $HOME still links to home. Empty for none.
	StowTree string
	// Prefs holds a store for each name in prefs.Stores.
	Prefs map[string]PrefStore
	// Checkpoint durably saves a state the run has reached, as the state
	// file. apply calls it before it changes an app setting, with the
	// setting's earlier value recorded, so a run that stops before saving
	// its final state still knows what to put back. Required when the plan
	// has app settings and the run is not a dry run.
	Checkpoint func(*State) error
	// Launchd is the user's launchd GUI domain. Required when the plan or the
	// previous state has LaunchAgents.
	Launchd Launchd
	// Job is the label of the launchd job this run executes in
	// ($XPC_SERVICE_NAME), or empty. apply never unloads that job, which
	// would kill the run: it writes the new plist and leaves the reload to a
	// run outside the job.
	Job string
	// LeaveLaunchAgents skips LaunchAgents entirely: none is installed,
	// loaded or removed, and their records carry over. The installer applies
	// this way before it installs packages, so a job that runs at load does
	// not start in the middle of the install.
	LeaveLaunchAgents bool
	// Sudo runs the hooks that need administrator rights (hooks.sudo), which
	// an unattended run reports instead. They read HookStdin, and each runs
	// as the foreground job of Terminal, the terminal the owner started the
	// run from, so that sudo can prompt there. Terminal is nil for none.
	Sudo      bool
	HookStdin io.Reader
	Terminal  *Terminal
	// HookOutput receives what hooks print, and checks' standard error.
	// Discarded when nil.
	HookOutput io.Writer
	// HookGrace is how long a hook or check that ran out of time, or whose
	// run was cancelled, gets to end after SIGTERM before apply kills what
	// is left of it. It also bounds the wait for a script's output to close
	// after the script exits. DefaultHookGrace when zero.
	HookGrace time.Duration
}

// Launchd loads and unloads jobs in the user's launchd GUI domain.
type Launchd interface {
	State(ctx context.Context, label string) (launchd.State, error)
	// Load bootstraps the plist at path; launchd starts the job if its plist says to.
	Load(ctx context.Context, path string) error
	// Unload boots the job out, stopping it if it runs.
	Unload(ctx context.Context, label string) error
}

// Action is one change apply makes, or would make in a dry run.
type Action struct {
	Kind   string // link, relink, unlink, copy, update-copy, remove-copy, write, remove, stub, unfold, move-home, retire, pref, update-pref, restore-pref, forget-pref (Forget), adopt, agent, update-agent, load, reload, unload, remove-agent, hook, teardown
	Path   string
	Detail string
}

// Problem is something apply refused to change; the owner has to decide.
type Problem struct {
	Path   string
	Detail string
}

// Waiting is a change apply leaves for a later run: a LaunchAgent's install
// until a path it needs exists, its reload or removal while that would stop
// the job in the middle of a run, a link held while a path that owns its
// place exists (link_unless_exists), putting back an app setting while its
// app is not available, or a feature whose check reports it pending until the
// event its detail names, such as a restart.
type Waiting struct {
	Subject string // the LaunchAgent's label, the link's path, the app setting's <store>:<key>, or the feature's id
	Reason  string
}

// Report lists what a run did and what it left alone.
type Report struct {
	Actions  []Action
	Problems []Problem
	Waiting  []Waiting
}

// spelling is one way to write a root's directory: as given, or with
// symlinks resolved.
type spelling struct {
	dir  string
	root int // index into Env.Roots
}

// rootPath is a path inside one of the roots.
type rootPath struct {
	root int
	rel  string
}

type runner struct {
	env       Env
	plan      *plan.Plan
	spellings []spelling
	prev      *State
	next      *State
	dryRun    bool
	report    Report
	// sources holds every planned link and copy source; unfolding leaves them
	// in place even before they are tracked.
	sources  map[rootPath]bool
	unfolded map[string]bool // folded directories handled this run
	// unrecorded maps the labels of LaunchAgents to remove that apply has no
	// record of installing to their plists: the retired installer's.
	unrecorded map[string]string
}

// Run converges the machine on p. prev is the state the last run saved; the
// returned state is what to save now, also when Run fails: then it holds what
// the run did on top of prev. With dryRun nothing on disk changes and the
// report lists what would. I/O failures stop the run; conflicts are reported
// as problems and leave the file untouched.
func Run(ctx context.Context, p *plan.Plan, prev *State, env Env, dryRun bool) (*Report, *State, error) {
	if len(env.Roots) == 0 {
		err := errors.New("apply: Env.Roots is required")
		return nil, nil, err
	}
	for _, root := range env.Roots {
		if root.Tracked == nil {
			err := fmt.Errorf("apply: root %s needs Tracked", root.Dir)
			return nil, nil, err
		}
	}
	if env.Launchd == nil && !env.LeaveLaunchAgents && (len(p.LaunchAgents) > 0 || len(p.OffAgents) > 0 || len(prev.Agents) > 0) {
		err := errors.New("apply: LaunchAgents need Env.Launchd, and launchd runs only on macOS")
		return nil, nil, err
	}
	if env.Checkpoint == nil && !dryRun && len(p.Prefs) > 0 {
		err := errors.New("apply: app settings need Env.Checkpoint")
		return nil, nil, err
	}
	r := &runner{env: env, plan: p, prev: prev, next: newState(), dryRun: dryRun,
		sources: map[rootPath]bool{}, unfolded: map[string]bool{}, unrecorded: map[string]string{}}
	for label, target := range p.OffAgents {
		_, recorded := prev.Agents[label]
		if !recorded {
			r.unrecorded[label] = target
		}
	}
	for i, root := range env.Roots {
		given := filepath.Clean(root.Dir)
		r.spellings = append(r.spellings, spelling{dir: given, root: i})
		resolved, err := filepath.EvalSymlinks(given)
		if err == nil && resolved != given {
			r.spellings = append(r.spellings, spelling{dir: resolved, root: i})
		}
	}
	for _, id := range p.Enabled {
		_, held := p.Held[id]
		if !held || prev.Features[id] {
			r.next.Features[id] = true
		}
	}
	for _, l := range p.Links {
		at, ok := r.locate(l.Source)
		if ok {
			r.sources[at] = true
		}
	}
	for _, c := range p.Copies {
		at, ok := r.locate(c.Source)
		if ok {
			r.sources[at] = true
		}
	}

	agents, teardownAgents := each(p.LaunchAgents, r.launchAgent), r.teardownAgents
	if env.LeaveLaunchAgents {
		maps.Copy(r.next.Agents, prev.Agents)
		agents, teardownAgents = skip, skip
	}
	steps := []step{
		each(p.Generated, r.generated),
		each(p.Links, r.link),
		each(p.Copies, r.copy),
		each(p.Stubs, r.stub),
		// After the copies, so a setting can name a file a copy installs,
		// such as a theme.
		each(p.Prefs, r.pref),
		each(p.Retire, r.retire),
		r.rescueStowTree,
		// After what the features install, which a hook may use, and before
		// their LaunchAgents start.
		each(p.Hooks, r.hook),
		agents,
		r.teardown,
		r.teardownPrefs,
		teardownAgents,
		// Once a removed feature's jobs have stopped.
		r.teardownHooks,
	}
	for _, run := range steps {
		err := run(ctx)
		if err != nil {
			report := &r.report
			partial := r.partial()
			return report, partial, err
		}
	}
	report := &r.report
	return report, r.next, nil
}

// step is one stage of a run.
type step func(context.Context) error

// skip is the step that does nothing.
func skip(context.Context) error { return nil }

// each returns the step that runs do on every item, stopping at the first
// error or once ctx ends.
func each[T any](items []T, do func(context.Context, T) error) step {
	run := func(ctx context.Context) error {
		for _, item := range items {
			err := ctx.Err()
			if err != nil {
				return err
			}
			err = do(ctx, item)
			if err != nil {
				return err
			}
		}
		return nil
	}
	return run
}

// partial is the state of a run that has not finished: what it recorded so
// far over what the last run saved. A record the run would have dropped is
// still there, and the next run looks at it again.
func (r *runner) partial() *State {
	s := r.prev.clone()
	s.overlay(r.next)
	return s
}

// checkpoint saves partial through Env.Checkpoint.
func (r *runner) checkpoint() error {
	err := r.env.Checkpoint(r.partial())
	if err != nil {
		err = fmt.Errorf("apply: saving the state before changing an app setting: %w", err)
		return err
	}
	return nil
}

// held reports whether the run leaves feature as it is; see plan.Plan.Held.
func (r *runner) held(feature string) bool {
	_, held := r.plan.Held[feature]
	return held
}

// carry keeps the record the last run saved under key, if it saved one: what
// the run leaves alone stays apply's.
func carry[K comparable, V any](next, prev map[K]V, key K) {
	rec, ok := prev[key]
	if ok {
		next[key] = rec
	}
}

func (r *runner) act(kind, path, detail string) {
	r.report.Actions = append(r.report.Actions, Action{Kind: kind, Path: path, Detail: detail})
}

func (r *runner) problem(path, detail string) {
	r.report.Problems = append(r.report.Problems, Problem{Path: path, Detail: detail})
}

func (r *runner) wait(subject, reason string) {
	r.report.Waiting = append(r.report.Waiting, Waiting{Subject: subject, Reason: reason})
}

// inRepo reports whether the symlink at link, whose destination is dest,
// points into one of the roots.
func (r *runner) inRepo(link, dest string) bool {
	if !filepath.IsAbs(dest) {
		dest = filepath.Join(filepath.Dir(link), dest)
	}
	dest = filepath.Clean(dest)
	for _, s := range r.spellings {
		if dest == s.dir || strings.HasPrefix(dest, s.dir+string(filepath.Separator)) {
			return true
		}
	}
	return false
}

// locate returns the root path is inside, under either spelling of the
// root's directory, and path relative to it.
func (r *runner) locate(path string) (rootPath, bool) {
	path = filepath.Clean(path)
	for _, s := range r.spellings {
		if strings.HasPrefix(path, s.dir+string(filepath.Separator)) {
			rel, err := filepath.Rel(s.dir, path)
			found := rootPath{root: s.root, rel: rel}
			inside := err == nil
			return found, inside
		}
	}
	return rootPath{}, false
}

// tracked reports whether git tracks the file at at.
func (r *runner) tracked(at rootPath) bool {
	tracked := r.env.Roots[at.root].Tracked(at.rel)
	return tracked
}

// foldedParents returns the directories between $HOME and target that are
// links into the repository: old stow foldings, through which a write would
// land in the repository. The outermost comes first.
func (r *runner) foldedParents(target string) []string {
	home := filepath.Clean(r.env.Home)
	var folded []string
	for dir := filepath.Dir(target); dir != home && strings.HasPrefix(dir, home+string(filepath.Separator)); dir = filepath.Dir(dir) {
		info, err := os.Lstat(dir)
		notLink := err != nil || info.Mode()&fs.ModeSymlink == 0
		if notLink {
			continue
		}
		dest, err := os.Readlink(dir)
		if err == nil && r.inRepo(dir, dest) {
			folded = append([]string{dir}, folded...)
		}
	}
	return folded
}

// prepare makes sure nothing between $HOME and target is a folded directory
// link, so writing target cannot write into the repository. It reports
// whether target sits under a directory a dry run only pretended to unfold.
func (r *runner) prepare(target string) (pretend bool, err error) {
	for _, dir := range r.foldedParents(target) {
		unfoldErr := r.unfold(dir)
		if unfoldErr != nil {
			return false, unfoldErr
		}
	}
	for dir := range r.unfolded {
		if r.dryRun && strings.HasPrefix(target, dir+string(filepath.Separator)) {
			return true, nil
		}
	}
	return false, nil
}

// unfold replaces a folded directory link with a real directory. Untracked
// files under the link's destination were written there by tools, through the
// link; they move to their place under the new directory instead of staying
// in the repository. Tracked files stay: the plan links the ones a feature
// installs.
func (r *runner) unfold(dir string) error {
	if r.unfolded[dir] {
		return nil
	}
	r.unfolded[dir] = true
	dest, err := os.Readlink(dir)
	if err != nil {
		err = fmt.Errorf("read link %s: %w", dir, err)
		return err
	}
	if !filepath.IsAbs(dest) {
		dest = filepath.Join(filepath.Dir(dir), dest)
	}
	dest = filepath.Clean(dest)
	r.act("unfold", dir, dest)

	var local []string
	err = filepath.WalkDir(dest, func(path string, d fs.DirEntry, err error) error {
		if errors.Is(err, fs.ErrNotExist) && path == dest {
			return fs.SkipAll // a dangling link has nothing behind it
		}
		if err != nil {
			return err
		}
		if d.IsDir() {
			return nil
		}
		at, ok := r.locate(path)
		if ok && (r.sources[at] || r.tracked(at)) {
			return nil
		}
		rel, err := filepath.Rel(dest, path)
		if err != nil {
			return err
		}
		local = append(local, rel)
		return nil
	})
	if err != nil {
		err = fmt.Errorf("list %s: %w", dest, err)
		return err
	}
	if r.dryRun {
		for _, rel := range local {
			r.act("move-home", filepath.Join(dir, rel), filepath.Join(dest, rel))
		}
		return nil
	}

	if len(local) == 0 {
		// Nothing to keep; the plan creates the directories it needs.
		err = os.Remove(dir)
		if err != nil {
			err = fmt.Errorf("unfold %s: %w", dir, err)
			return err
		}
		return nil
	}
	// The files gather in a sibling first, so the link is replaced in one
	// rename. A crash in between leaves them in <dir>.dotfiles-unfold-<pid>.
	staging := fmt.Sprintf("%s.dotfiles-unfold-%d", dir, os.Getpid())
	err = os.Mkdir(staging, 0o700)
	if err != nil {
		err = fmt.Errorf("unfold %s: %w", dir, err)
		return err
	}
	for _, rel := range local {
		from, to := filepath.Join(dest, rel), filepath.Join(staging, rel)
		err = os.MkdirAll(filepath.Dir(to), 0o700)
		if err != nil {
			err = fmt.Errorf("unfold %s: %w", dir, err)
			return err
		}
		err = move(from, to)
		if err != nil {
			err = fmt.Errorf("unfold %s: move %s: %w", dir, from, err)
			return err
		}
		r.act("move-home", filepath.Join(dir, rel), from)
	}
	err = os.Remove(dir)
	if err != nil {
		err = fmt.Errorf("unfold %s: %w", dir, err)
		return err
	}
	err = os.Rename(staging, dir)
	if err != nil {
		err = fmt.Errorf("unfold %s: %w", dir, err)
		return err
	}
	r.removeEmptyDirs(dest)
	return nil
}

// removeEmptyDirs removes the directories unfolding left empty: those under
// root, root itself, and then its parents up to the checkout's root. Git does
// not track directories, so an empty one in a checkout is clutter.
func (r *runner) removeEmptyDirs(root string) {
	var dirs []string
	_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err == nil && d.IsDir() {
			dirs = append(dirs, path)
		}
		return nil
	})
	for i := len(dirs) - 1; i >= 0; i-- {
		_ = os.Remove(dirs[i]) // fails, as intended, unless the directory is empty
	}
	for dir := filepath.Dir(root); ; dir = filepath.Dir(dir) {
		_, inside := r.locate(dir)
		stop := !inside || os.Remove(dir) != nil
		if stop {
			return
		}
	}
}

// move renames from to to, copying across file systems when it must.
func move(from, to string) error {
	err := os.Rename(from, to)
	if err == nil {
		return nil
	}
	info, err := os.Lstat(from)
	if err != nil {
		return err
	}
	mode := info.Mode()
	if mode&fs.ModeSymlink != 0 {
		err = copyLink(from, to)
	} else {
		err = copyFile(from, to, mode.Perm())
	}
	if err != nil {
		return err
	}
	err = os.Remove(from)
	return err
}

// copyLink makes to a link to what the link at from points to.
func copyLink(from, to string) error {
	dest, err := os.Readlink(from)
	if err != nil {
		return err
	}
	err = os.Symlink(dest, to)
	return err
}

// copyFile writes the file at from to to with perm.
func copyFile(from, to string, perm fs.FileMode) error {
	data, err := os.ReadFile(from)
	if err != nil {
		return err
	}
	err = atomicfile.Write(to, data, perm)
	return err
}

// retire removes an old install path that is still a link into the repository,
// or, when stow folded a directory above it, unfolds that directory first.
func (r *runner) retire(_ context.Context, target string) error {
	pretend, err := r.prepare(target)
	if err != nil || pretend {
		return err
	}
	info, err := os.Lstat(target)
	notLink := err != nil || info.Mode()&fs.ModeSymlink == 0
	if notLink {
		return nil
	}
	dest, err := os.Readlink(target)
	if err != nil || !r.inRepo(target, dest) {
		return nil
	}
	r.act("retire", target, dest)
	if r.dryRun {
		return nil
	}
	err = os.Remove(target)
	if err != nil {
		err = fmt.Errorf("remove %s: %w", target, err)
		return err
	}
	return nil
}

// rescueStowTree moves home each file left in the retired stow tree that
// $HOME links to, directly or through a folded parent directory, and reports
// the rest: nothing installs them any more, and they are the owner's data.
func (r *runner) rescueStowTree(ctx context.Context) error {
	root := r.env.StowTree
	if root == "" {
		return nil
	}
	_, lstatErr := os.Lstat(root)
	if errors.Is(lstatErr, fs.ErrNotExist) {
		return nil
	}
	var files []string
	err := filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if !d.IsDir() {
			files = append(files, path)
		}
		return nil
	})
	if err != nil {
		err = fmt.Errorf("list %s: %w", root, err)
		return err
	}
	for _, file := range files {
		ctxErr := ctx.Err()
		if ctxErr != nil {
			return ctxErr
		}
		rel, err := filepath.Rel(root, file)
		if err != nil {
			return err
		}
		_, under, found := strings.Cut(filepath.ToSlash(rel), "/")
		at, ok := r.locate(file)
		if !found || (ok && r.tracked(at)) {
			continue // a package's own README, or a file git still tracks
		}
		target := filepath.Join(r.env.Home, filepath.FromSlash(under))
		pretend, err := r.prepare(target)
		if err != nil {
			return err
		}
		if pretend {
			continue // a dry run's unfold already listed it
		}
		_, err = os.Lstat(file)
		if errors.Is(err, fs.ErrNotExist) {
			continue // unfolding moved it home
		}
		dest, err := os.Readlink(target)
		if err == nil && sameFile(target, dest, file) {
			r.act("move-home", target, file)
			if !r.dryRun {
				err = moveOver(file, target)
				if err != nil {
					return err
				}
			}
			continue
		}
		base := filepath.Base(file)
		if base == ".DS_Store" {
			// Finder's view settings for a directory it showed; nothing to keep.
			r.act("remove", file, "")
			if !r.dryRun {
				err = os.Remove(file)
				if err != nil {
					err = fmt.Errorf("remove %s: %w", file, err)
					return err
				}
			}
			continue
		}
		r.problem(file, "left in the retired stow tree and not installed any more; move it where it belongs, or delete it")
	}
	if !r.dryRun {
		r.removeEmptyDirs(root)
		_ = os.Remove(root)
	}
	return nil
}

// sameFile reports whether the link at link, whose destination is dest,
// points at file.
func sameFile(link, dest, file string) bool {
	if !filepath.IsAbs(dest) {
		dest = filepath.Join(filepath.Dir(link), dest)
	}
	same := filepath.Clean(dest) == filepath.Clean(file)
	return same
}

// moveOver replaces the link at target with file, in one rename once the
// file is beside it.
func moveOver(file, target string) error {
	tmp := fmt.Sprintf("%s.dotfiles-home-%d", target, os.Getpid())
	err := move(file, tmp)
	if err != nil {
		err = fmt.Errorf("move %s home: %w", file, err)
		return err
	}
	err = os.Rename(tmp, target)
	if err != nil {
		err = fmt.Errorf("move %s home: %w", file, err)
		return err
	}
	return nil
}

func (r *runner) mkdirParent(path string) error {
	if r.dryRun {
		return nil
	}
	err := os.MkdirAll(filepath.Dir(path), 0o700)
	if err != nil {
		err = fmt.Errorf("create %s: %w", filepath.Dir(path), err)
		return err
	}
	return nil
}

func (r *runner) generated(_ context.Context, f plan.File) error {
	sum := hash(f.Content)
	existing, err := os.ReadFile(f.Path)
	if err == nil && bytes.Equal(existing, f.Content) {
		r.next.Generated[f.Path] = sum
		return nil
	} else if err != nil && !errors.Is(err, fs.ErrNotExist) {
		err = fmt.Errorf("read %s: %w", f.Path, err)
		return err
	}
	r.act("write", f.Path, "")
	if !r.dryRun {
		err = r.mkdirParent(f.Path)
		if err != nil {
			return err
		}
		err = atomicfile.Write(f.Path, f.Content, 0o644)
		if err != nil {
			return err
		}
	}
	r.next.Generated[f.Path] = sum
	return nil
}

func (r *runner) link(_ context.Context, l plan.Link) error {
	keepPrevious := func() {
		carry(r.next.Links, r.prev.Links, l.Target)
	}
	if r.held(l.Feature) {
		keepPrevious()
		return nil
	}
	// Checked before prepare, which may unfold a parent: a held link changes
	// nothing on disk.
	for _, path := range l.UnlessExists {
		_, err := os.Lstat(path)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			r.problem(path, fmt.Sprintf("cannot tell whether it exists, which holds %s back: %v", l.Target, err))
		} else {
			r.wait(l.Target, "left alone while "+path+" exists")
		}
		keepPrevious()
		return nil
	}
	pretend, err := r.prepare(l.Target)
	if err != nil {
		return err
	}
	info, err := os.Lstat(l.Target)
	if pretend {
		info, err = nil, fs.ErrNotExist
	}
	switch {
	case errors.Is(err, fs.ErrNotExist):
		r.act("link", l.Target, l.Source)
		mkdirParentErr := r.mkdirParent(l.Target)
		if mkdirParentErr != nil {
			return mkdirParentErr
		}
		if !r.dryRun {
			symlinkErr := os.Symlink(l.Source, l.Target)
			if symlinkErr != nil {
				err = fmt.Errorf("link %s: %w", l.Target, symlinkErr)
				return err
			}
		}
	case err != nil:
		err = fmt.Errorf("inspect %s: %w", l.Target, err)
		return err
	case info.Mode()&fs.ModeSymlink != 0:
		dest, err := os.Readlink(l.Target)
		if err != nil {
			err = fmt.Errorf("read link %s: %w", l.Target, err)
			return err
		}
		if dest == l.Source {
			break
		}
		if !r.inRepo(l.Target, dest) {
			r.problem(l.Target, fmt.Sprintf("a link to %s is in the way; remove it to let dotfiles manage this file", dest))
			keepPrevious()
			return nil
		}
		r.act("relink", l.Target, l.Source)
		if !r.dryRun {
			err = replaceWithSymlink(l.Source, l.Target)
			if err != nil {
				return err
			}
		}
	default:
		r.problem(l.Target, "a file is in the way; compare it with "+l.Source+", keep what you need, and move it aside")
		keepPrevious()
		return nil
	}
	r.next.Links[l.Target] = l.Source
	return nil
}

func (r *runner) copy(_ context.Context, c plan.Copy) error {
	if r.held(c.Feature) {
		carry(r.next.Copies, r.prev.Copies, c.Target)
		return nil
	}
	content, err := os.ReadFile(c.Source)
	if err != nil {
		err = fmt.Errorf("read %s: %w", c.Source, err)
		return err
	}
	srcInfo, err := os.Stat(c.Source)
	if err != nil {
		err = fmt.Errorf("inspect %s: %w", c.Source, err)
		return err
	}
	want := hash(content)
	prev, hadPrev := r.prev.Copies[c.Target]
	record := CopyRecord{Source: c.Source, SHA256: want}

	pretend, err := r.prepare(c.Target)
	if err != nil {
		return err
	}

	write := func(kind string) error {
		r.act(kind, c.Target, c.Source)
		if r.dryRun {
			return nil
		}
		mkdirParentErr := r.mkdirParent(c.Target)
		if mkdirParentErr != nil {
			return mkdirParentErr
		}
		writeErr := atomicfile.Write(c.Target, content, srcInfo.Mode().Perm())
		return writeErr
	}

	info, err := os.Lstat(c.Target)
	if pretend {
		info, err = nil, fs.ErrNotExist
	}
	switch {
	case errors.Is(err, fs.ErrNotExist):
		writeErr := write("copy")
		if writeErr != nil {
			return writeErr
		}
	case err != nil:
		err = fmt.Errorf("inspect %s: %w", c.Target, err)
		return err
	case info.Mode()&fs.ModeSymlink != 0:
		dest, err := os.Readlink(c.Target)
		if err != nil {
			err = fmt.Errorf("read link %s: %w", c.Target, err)
			return err
		}
		if !r.inRepo(c.Target, dest) {
			r.problem(c.Target, fmt.Sprintf("a link to %s is in the way of a managed copy", dest))
			return nil
		}
		err = write("copy")
		if err != nil {
			return err
		}
	case !info.Mode().IsRegular():
		r.problem(c.Target, "something other than a file is in the way of a managed copy")
		return nil
	default:
		existing, err := os.ReadFile(c.Target)
		if err != nil {
			err = fmt.Errorf("read %s: %w", c.Target, err)
			return err
		}
		got := hash(existing)
		switch {
		case got == want:
		case hadPrev && got == prev.SHA256:
			// Unchanged since apply wrote it; the repository's version moved on.
			err = write("update-copy")
			if err != nil {
				return err
			}
		default:
			r.problem(c.Target, "edited here since dotfiles last wrote it; keep this version with `dotfiles adopt "+c.Target+"`, or delete the file to take the repository's")
			if hadPrev {
				r.next.Copies[c.Target] = prev
			}
			return nil
		}
	}
	r.next.Copies[c.Target] = record
	return nil
}

func (r *runner) stub(_ context.Context, s plan.Stub) error {
	if r.held(s.Feature) {
		carry(r.next.Stubs, r.prev.Stubs, s.Path)
		return nil
	}
	line := s.Line + "\n"
	pretend, err := r.prepare(s.Path)
	if err != nil {
		return err
	}
	info, err := os.Lstat(s.Path)
	if pretend {
		info, err = nil, fs.ErrNotExist
	}
	switch {
	case errors.Is(err, fs.ErrNotExist):
		r.act("stub", s.Path, s.Line)
		if !r.dryRun {
			mkdirParentErr := r.mkdirParent(s.Path)
			if mkdirParentErr != nil {
				return mkdirParentErr
			}
			writeErr := atomicfile.Write(s.Path, []byte(line), 0o644)
			if writeErr != nil {
				return writeErr
			}
		}
		r.next.Stubs[s.Path] = true
	case err != nil:
		err = fmt.Errorf("inspect %s: %w", s.Path, err)
		return err
	case info.Mode()&fs.ModeSymlink != 0:
		dest, err := os.Readlink(s.Path)
		if err != nil {
			err = fmt.Errorf("read link %s: %w", s.Path, err)
			return err
		}
		if !r.inRepo(s.Path, dest) {
			r.problem(s.Path, fmt.Sprintf("a link to %s is in the way of a local stub", dest))
			return nil
		}
		// The tracked file used to be linked here directly; the stub takes
		// its place, so installers that append write the local file.
		r.act("stub", s.Path, s.Line)
		if !r.dryRun {
			err = atomicfile.Write(s.Path, []byte(line), 0o644)
			if err != nil {
				return err
			}
		}
		r.next.Stubs[s.Path] = true
	default:
		if s.KeepExisting {
			break
		}
		content, err := os.ReadFile(s.Path)
		if err != nil {
			err = fmt.Errorf("read %s: %w", s.Path, err)
			return err
		}
		detail := stubProblem(content, s)
		if detail != "" {
			r.problem(s.Path, detail)
			return nil
		}
	}
	if r.prev.Stubs[s.Path] {
		r.next.Stubs[s.Path] = true
	}
	return nil
}

// stubProblem says what an existing entry point needs so it loads the shared
// configuration, or "" when it has the stub's line, before any of the
// keywords the stub names.
func stubProblem(content []byte, s plan.Stub) string {
	where := ""
	if len(s.Before) > 0 {
		where = " before the first " + strings.Join(s.Before, " or ") + " line"
	}
	keyword := -1
	for i, line := range strings.Split(string(content), "\n") {
		line = strings.TrimSpace(line)
		if line == s.Line {
			if keyword >= 0 {
				problem := "move this line" + where + ", or it applies only inside that block: " + s.Line
				return problem
			}
			return ""
		}
		if keyword < 0 && startsWithKeyword(line, s.Before) {
			keyword = i
		}
	}
	problem := "add this line" + where + " so it loads the shared configuration: " + s.Line
	return problem
}

// startsWithKeyword reports whether line's first word is one of keywords,
// ignoring case as ssh_config does.
func startsWithKeyword(line string, keywords []string) bool {
	first, _, _ := strings.Cut(line, " ")
	first, _, _ = strings.Cut(first, "\t")
	for _, k := range keywords {
		if strings.EqualFold(first, k) {
			return true
		}
	}
	return false
}

// teardown removes what an earlier run installed for features no longer in
// the plan, when it is still exactly what apply left there.
func (r *runner) teardown(ctx context.Context) error {
	p := r.plan
	want := map[string]bool{}
	for _, l := range p.Links {
		want[l.Target] = true
	}
	for _, c := range p.Copies {
		want[c.Target] = true
	}
	for _, f := range p.Generated {
		want[f.Path] = true
	}

	for _, target := range sortedKeys(r.prev.Links) {
		if want[target] {
			continue
		}
		err := ctx.Err()
		if err != nil {
			return err
		}
		dest, err := os.Readlink(target)
		if err != nil || dest != r.prev.Links[target] {
			continue // gone, or replaced by the owner: no longer apply's
		}
		r.act("unlink", target, dest)
		if !r.dryRun {
			err = os.Remove(target)
			if err != nil {
				err = fmt.Errorf("remove %s: %w", target, err)
				return err
			}
		}
	}
	for _, target := range sortedKeys(r.prev.Copies) {
		if want[target] {
			continue
		}
		content, err := os.ReadFile(target)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		} else if err != nil {
			err = fmt.Errorf("read %s: %w", target, err)
			return err
		}
		got := hash(content)
		if got != r.prev.Copies[target].SHA256 {
			r.problem(target, "no longer managed, but edited since dotfiles wrote it, so it was left in place")
			continue
		}
		r.act("remove-copy", target, "")
		if !r.dryRun {
			err = os.Remove(target)
			if err != nil {
				err = fmt.Errorf("remove %s: %w", target, err)
				return err
			}
		}
	}
	for _, path := range sortedKeys(r.prev.Generated) {
		if want[path] {
			continue
		}
		content, err := os.ReadFile(path)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			// Still recorded, so a later run removes it once it can be read.
			r.next.Generated[path] = r.prev.Generated[path]
			r.problem(path, fmt.Sprintf("no longer generated, and it could not be read, so it was left in place: %v", err))
			continue
		}
		got := hash(content)
		if got != r.prev.Generated[path] {
			r.problem(path, "no longer generated, but edited since dotfiles wrote it, so it was left in place")
			continue
		}
		r.act("remove", path, "")
		if !r.dryRun {
			err = os.Remove(path)
			if err != nil {
				err = fmt.Errorf("remove %s: %w", path, err)
				return err
			}
		}
	}
	return nil
}

func hash(b []byte) string {
	sum := sha256.Sum256(b)
	digest := hex.EncodeToString(sum[:])
	return digest
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}

// replaceWithSymlink swaps whatever is at target for a link to source in one
// rename.
func replaceWithSymlink(source, target string) error {
	tmp := fmt.Sprintf("%s.dotfiles-link-%d", target, os.Getpid())
	_ = os.Remove(tmp)
	err := os.Symlink(source, tmp)
	if err != nil {
		err = fmt.Errorf("link %s: %w", target, err)
		return err
	}
	err = os.Rename(tmp, target)
	if err != nil {
		_ = os.Remove(tmp)
		err = fmt.Errorf("link %s: %w", target, err)
		return err
	}
	return nil
}
