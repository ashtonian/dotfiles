// Command dotfiles converges this machine on the features its profiles and
// machine manifest enable. See docs/MACHINE-FEATURES.md.
//
// Usage:
//
//	dotfiles init --profiles a,b [--overlays x,y] [--force]
//	                                        write this machine's manifest
//	dotfiles apply [--dry-run|--sudo]       install, update and remove what the features say,
//	                                        LaunchAgents and hooks included; --sudo also runs
//	                                        the hooks that need administrator rights
//	dotfiles doctor                         report drift and conflicts without changing anything,
//	                                        and the LaunchAgents waiting for a later run
//	dotfiles status [--json]                list every feature, whether it is enabled, and why
//	dotfiles check                          validate the manifests and plan this machine, reading nothing under $HOME
//	dotfiles overlays                       print the checkout directory of each of this machine's overlays
//	dotfiles adopt <target>...              make local edits to managed copies (a path) or app
//	                                        settings (<store>:<key>) the repository's version
//	dotfiles forget <store>:<key>...        drop the earlier values of app settings whose app is gone
//
// Every command takes --home, --repo, --overlay-dir and --machine, which say
// where this machine's files are. A command takes only the other flags it
// acts on, before its arguments: `dotfiles <command> -h` lists them, and a
// flag it does not take is a usage error that changes nothing.
//
// apply, adopt and forget change what dotfiles manages, so each takes the
// state directory's apply.lock before it reads the manifests and the state,
// and holds it until it has saved what it did. apply --dry-run and doctor
// change nothing and take no lock.
//
// apply leaves the problems it could not resolve in the state directory's
// attention file, which dotfiles.sync's zshrc shows in every new terminal. A
// run that stops early leaves its error there as the first line.
//
// Exit status: 0 done; 1 doctor or apply left problems for the owner; 2 the
// manifests are invalid or contradict each other, or the machine has none; 64
// usage, or adopt named something that is not a managed copy or app setting;
// 70 an I/O failure, a report that could not be written included.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strings"
	"syscall"
	"text/tabwriter"
	"time"

	"github.com/ashtonian/dotfiles/internal/apply"
	"github.com/ashtonian/dotfiles/internal/atomicfile"
	"github.com/ashtonian/dotfiles/internal/inventory"
	"github.com/ashtonian/dotfiles/internal/launchd"
	"github.com/ashtonian/dotfiles/internal/manifest"
	"github.com/ashtonian/dotfiles/internal/plan"
	"github.com/ashtonian/dotfiles/internal/prefs"
	"github.com/ashtonian/dotfiles/internal/resolve"
)

// retiredStowTree is where the stow packages lived before the features; apply
// moves home what tools left in it (see apply.Env.StowTree).
const retiredStowTree = "stow"

const (
	exitOK       = 0
	exitProblems = 1
	exitManifest = 2
	exitUsage    = 64
	exitIO       = 70
)

const usage = "usage: dotfiles init|apply|doctor|status|check|overlays|adopt|forget [flags]"

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	code := run(ctx, os.Args[1:], os.Stdin, os.Stdout, os.Stderr)
	stop()
	os.Exit(code)
}

// printer writes one stream of a run's output and keeps the first write that
// failed, so a command prints freely and the failure is handled once.
type printer struct {
	w   io.Writer
	err error
}

func (p *printer) printf(format string, args ...any) {
	_, err := fmt.Fprintf(p.w, format, args...)
	p.keep(err)
}

func (p *printer) println(args ...any) {
	_, err := fmt.Fprintln(p.w, args...)
	p.keep(err)
}

func (p *printer) keep(err error) {
	if p.err == nil {
		p.err = err
	}
}

// Write lets an encoder or a table print through the printer.
func (p *printer) Write(b []byte) (int, error) {
	n, err := p.w.Write(b)
	p.keep(err)
	return n, err
}

// cli is one invocation: its input, its output and the user's home directory.
type cli struct {
	home   string // the default of --home
	stdin  io.Reader
	out    *printer
	errOut *printer
}

func run(ctx context.Context, args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	c := &cli{stdin: stdin, out: &printer{w: stdout}, errOut: &printer{w: stderr}}
	if len(args) == 0 {
		c.errOut.println(usage)
		return exitUsage
	}
	home, err := os.UserHomeDir()
	if err != nil {
		c.errOut.println("dotfiles: find home directory:", err)
		return exitIO
	}
	c.home = home

	name := args[0]
	rest := args[1:]
	var code int
	switch name {
	case "init":
		code = c.init(rest)
	case "apply":
		code = c.apply(ctx, rest)
	case "doctor":
		code = c.doctor(ctx, rest)
	case "status":
		code = c.status(ctx, rest)
	case "check":
		code = c.check(ctx, rest)
	case "overlays":
		code = c.overlays(rest)
	case "adopt":
		code = c.adopt(ctx, rest)
	case "forget":
		code = c.forget(ctx, rest)
	default:
		c.errOut.printf("dotfiles: unknown command %q; want init, apply, doctor, status, check, overlays, adopt or forget\n", name)
		return exitUsage
	}
	if c.out.err != nil {
		// A failure the command reported itself names more than this one does.
		c.errOut.println("dotfiles: writing output:", c.out.err)
		if code == exitOK {
			code = exitIO
		}
	}
	return code
}

// locations are where one run's files are, as the flags every command takes
// say.
type locations struct {
	home, repo, overlays, machine string
}

// paths are the locations one run works with.
type paths struct {
	home, repo, machine, generated, state, lock string
	attention                                   string // the problems the last apply left
	config                                      string // ~/.config
	overlays                                    string // holds one checkout per overlay, named for it
}

// paths completes the locations with the files dotfiles keeps under them.
func (l *locations) paths() paths {
	// Always ~/.config: the stubs and the shared git and ssh configs name it
	// literally, so XDG_CONFIG_HOME pointing elsewhere is reported, not followed.
	config := filepath.Join(l.home, ".config")
	stateHome := envOr("XDG_STATE_HOME", filepath.Join(l.home, ".local", "state"))
	p := paths{
		config:    config,
		home:      l.home,
		repo:      l.repo,
		overlays:  l.overlays,
		machine:   l.machine,
		generated: filepath.Join(config, "dotfiles", "generated"),
		state:     filepath.Join(stateHome, "dotfiles", "applied.json"),
		lock:      filepath.Join(stateHome, "dotfiles", "apply.lock"),
		attention: filepath.Join(stateHome, "dotfiles", "attention"),
	}
	if p.machine == "" {
		p.machine = filepath.Join(config, "dotfiles", "machine.toml")
	}
	return p
}

// flagSet starts one command's flags with the locations, which every command
// takes. The command adds the flags it acts on, so any other is refused before
// the command does anything.
func (c *cli) flagSet(command string) (*flag.FlagSet, *locations) {
	flags := flag.NewFlagSet("dotfiles "+command, flag.ContinueOnError)
	flags.SetOutput(c.errOut.w)
	loc := &locations{}
	flags.StringVar(&loc.home, "home", c.home, "home directory to manage")
	flags.StringVar(&loc.repo, "repo", envOr("DOTFILES_DIR", filepath.Join(c.home, ".dotfiles")), "repository checkout")
	flags.StringVar(&loc.overlays, "overlay-dir", envOr("DOTFILES_OVERLAY_DIR", filepath.Join(c.home, ".dotfiles-overlays")), "directory holding one checkout per overlay, named for it")
	flags.StringVar(&loc.machine, "machine", "", "machine manifest (default <home>/.config/dotfiles/machine.toml)")
	return flags, loc
}

// parse reads one command's arguments; false is a usage error it has
// reported. operands says whether the command takes arguments after its flags.
func (c *cli) parse(flags *flag.FlagSet, args []string, operands bool) bool {
	err := flags.Parse(args)
	if err != nil {
		return false // Parse printed the error and the command's flags
	}
	given := flags.Args()
	if !operands && len(given) > 0 {
		c.errOut.printf("%s: unexpected arguments %v\n", flags.Name(), given)
		return false
	}
	return true
}

// exitCode is the exit status that names err's kind.
func exitCode(err error) int {
	if errors.Is(err, apply.ErrNotManaged) || errors.Is(err, apply.ErrNotForgettable) {
		return exitUsage
	}
	if errors.Is(err, manifest.ErrInvalid) || errors.Is(err, manifest.ErrNoMachine) || errors.Is(err, manifest.ErrNoOverlay) ||
		errors.Is(err, resolve.ErrConflict) || errors.Is(err, plan.ErrPlan) {
		return exitManifest
	}
	return exitIO
}

// fail reports err and returns its exit status.
func (c *cli) fail(err error) int {
	c.errOut.println("dotfiles:", err)
	code := exitCode(err)
	return code
}

// lock takes the lock every command that changes managed state holds, waiting
// up to wait for a run that has it and saying so.
func (c *cli) lock(ctx context.Context, path string, wait time.Duration) (func() error, error) {
	lockCtx, cancel := context.WithTimeout(ctx, wait)
	defer cancel()
	waiting := func() {
		c.errOut.printf("dotfiles: waiting up to %s for another dotfiles run to finish (%s)\n", wait, path)
	}
	unlock, err := apply.Lock(lockCtx, path, waiting)
	return unlock, err
}

// release gives the lock back and returns the command's exit status: code,
// unless the command succeeded and the lock could not be released.
func (c *cli) release(unlock func() error, code int) int {
	err := unlock()
	if err == nil {
		return code
	}
	c.errOut.println("dotfiles: releasing the apply lock:", err)
	if code == exitOK {
		return exitIO
	}
	return code
}

type loaded struct {
	roots    []manifest.Root // the repository first, then the machine's overlays
	sources  []plan.Root     // each root with the files it offers, in the same order
	features map[string]*manifest.Feature
	result   *resolve.Result
}

// roots returns the repository's root followed by the named overlays'.
func (p paths) roots(overlays []string) ([]manifest.Root, error) {
	extra, err := manifest.OverlayRoots(p.overlays, overlays)
	if err != nil {
		return nil, err
	}
	roots := append([]manifest.Root{{Dir: p.repo}}, extra...)
	return roots, nil
}

// load reads the machine manifest, the features and profiles of its roots
// and the files each root offers, and resolves which features are on. Listing
// one checkout's files takes at most gitTimeout.
func load(ctx context.Context, p paths, gitTimeout time.Duration) (*loaded, error) {
	machine, err := manifest.LoadMachine(p.machine)
	if errors.Is(err, manifest.ErrNoMachine) {
		profiles, perr := manifest.LoadProfiles(manifest.Root{Dir: p.repo})
		if perr != nil {
			return nil, perr
		}
		err = fmt.Errorf("%w; run `dotfiles init --profiles <names>` with profiles from %v", err, sortedKeys(profiles))
		return nil, err
	}
	if err != nil {
		return nil, err
	}
	roots, err := p.roots(machine.Overlays)
	if err != nil {
		return nil, err
	}
	features, err := manifest.LoadFeatures(roots...)
	if err != nil {
		return nil, err
	}
	profiles, err := manifest.LoadProfiles(roots...)
	if err != nil {
		return nil, err
	}
	result, err := resolve.Resolve(features, profiles, machine, runtime.GOOS)
	if err != nil {
		return nil, err
	}
	tree := &loaded{roots: roots, features: features, result: result}
	for _, root := range roots {
		files, readErr := inventory.Read(ctx, root.Dir, gitTimeout)
		if readErr != nil {
			return nil, readErr
		}
		tree.sources = append(tree.sources, plan.Root{Dir: root.Dir, Files: files})
	}
	return tree, nil
}

// plan builds the desired state for this machine from what load resolved.
// installed holds the features the saved state lists as installed, which
// decides what a held feature keeps; nil for a plan that is only checked.
func (l *loaded) plan(p paths, installed map[string]bool) (*plan.Plan, error) {
	selection := plan.Selection{Enabled: l.result.Order, Held: l.result.Held(l.features), Installed: installed}
	built, err := plan.Build(l.features, selection, l.result.Values(), l.result.PrefLayers,
		plan.Env{Home: p.home, GeneratedDir: p.generated, GOOS: runtime.GOOS, Roots: l.sources})
	return built, err
}

// planned is this machine's manifests, the state the last apply saved and the
// plan the two give.
type planned struct {
	loaded *loaded
	prev   *apply.State
	plan   *plan.Plan
}

// loadPlan reads the manifests and the saved state and plans this machine
// from them.
func loadPlan(ctx context.Context, p paths, gitTimeout time.Duration) (planned, error) {
	l, err := load(ctx, p, gitTimeout)
	if err != nil {
		return planned{}, err
	}
	prev, err := apply.LoadState(p.state)
	if err != nil {
		return planned{}, err
	}
	pl, err := l.plan(p, prev.Features)
	if err != nil {
		return planned{}, err
	}
	read := planned{loaded: l, prev: prev, plan: pl}
	return read, nil
}

// prefStores builds the store for each app in prefs.Stores.
func prefStores(home, muxyApp string, appTimeout time.Duration) map[string]apply.PrefStore {
	stores := map[string]apply.PrefStore{
		"claude": prefs.NewClaude(home),
		"muxy":   prefs.NewMuxy(prefs.MuxyCommands(home, muxyApp), appTimeout),
	}
	return stores
}

// addGitTimeout adds the limit of every command that plans, which lists the
// files of each checkout it reads.
func addGitTimeout(flags *flag.FlagSet) *time.Duration {
	limit := flags.Duration("git-timeout", 30*time.Second, "how long reading one checkout with git may take")
	return limit
}

// convergeFlags are the limits apply and doctor share.
type convergeFlags struct {
	gitTimeout       *time.Duration
	launchctlTimeout *time.Duration
	appTimeout       *time.Duration
	hookGrace        *time.Duration
	launchAgents     *bool
}

func addConvergeFlags(flags *flag.FlagSet) convergeFlags {
	added := convergeFlags{
		gitTimeout:       addGitTimeout(flags),
		launchctlTimeout: flags.Duration("launchctl-timeout", 30*time.Second, "how long one launchctl call may take"),
		appTimeout:       flags.Duration("app-timeout", 15*time.Second, "how long one call to an app's settings command may take"),
		hookGrace: flags.Duration("hook-grace", apply.DefaultHookGrace,
			"how long a hook or check that ran out of time gets to end before what is left of it is killed"),
		launchAgents: flags.Bool("launch-agents", true, "install, load and remove LaunchAgents; false leaves them as they are"),
	}
	return added
}

// convergence is one apply or preview: its limits and its launchd domain.
type convergence struct {
	dryRun bool
	// doctor also prints what waits for a later run and where each app
	// setting comes from.
	doctor           bool
	gitTimeout       time.Duration
	launchctl        string
	launchctlTimeout time.Duration
	launchAgents     bool
	stores           map[string]apply.PrefStore
	hookGrace        time.Duration
	// sudo runs the hooks that need administrator rights, reading stdin and,
	// when the run has one, as the foreground job of terminal.
	sudo     bool
	terminal *apply.Terminal
}

// convergence builds the run the shared flags describe on the home at p.
func (f convergeFlags) convergence(p paths) (convergence, error) {
	if *f.hookGrace <= 0 {
		err := fmt.Errorf("--hook-grace is %s; it has to be more than zero", *f.hookGrace)
		return convergence{}, err
	}
	run := convergence{
		gitTimeout:       *f.gitTimeout,
		launchctl:        envOr("DOTFILES_LAUNCHCTL", "/bin/launchctl"),
		launchctlTimeout: *f.launchctlTimeout,
		launchAgents:     *f.launchAgents,
		stores:           prefStores(p.home, os.Getenv("DOTFILES_MUXY_APP"), *f.appTimeout),
		hookGrace:        *f.hookGrace,
	}
	return run, nil
}

// apply converges the machine under the apply lock, or with --dry-run reports
// what that would change.
func (c *cli) apply(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("apply")
	shared := addConvergeFlags(flags)
	dryRun := flags.Bool("dry-run", false, "report what would change without changing it")
	sudo := flags.Bool("sudo", false, "also run the hooks that need administrator rights, which ask for your password in this terminal")
	lockWait := flags.Duration("lock-wait", time.Minute, "how long to wait for another run to finish")
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	if *sudo && *dryRun {
		c.errOut.println("dotfiles apply: --sudo runs hooks, so it does not go with --dry-run")
		return exitUsage
	}
	p := loc.paths()
	run, flagErr := shared.convergence(p)
	if flagErr != nil {
		c.errOut.println("dotfiles apply:", flagErr)
		return exitUsage
	}
	if *sudo {
		run.sudo = true
		terminal, termErr := apply.OpenTerminal()
		switch {
		case termErr == nil:
			run.terminal = terminal
			defer func() {
				// Nothing is written through it, so a failed close loses nothing.
				_ = terminal.Close()
			}()
		case !errors.Is(termErr, apply.ErrNoTerminal):
			code := c.fail(termErr)
			return code
		}
	}
	if *dryRun {
		run.dryRun = true
		left, err := c.converge(ctx, p, run)
		code := c.settle(left, err)
		return code
	}

	unlock, err := c.lock(ctx, p.lock, *lockWait)
	if err != nil {
		code := c.fail(err)
		return code
	}
	left, err := c.converge(ctx, p, run)
	code := c.settle(left, err)
	notice := left.problems
	if err != nil {
		// A run that stopped early settled nothing after the point it
		// stopped at, so what it left says so first.
		notice = append([]string{"apply did not finish: " + oneLine(err.Error())}, notice...)
	}
	err = writeAttention(p.attention, notice)
	if err != nil {
		c.errOut.println("dotfiles:", err)
		if code == exitOK || code == exitProblems {
			code = exitIO
		}
	}
	code = c.release(unlock, code)
	return code
}

// doctor reports what apply would change and what waits for a later run,
// changing nothing.
func (c *cli) doctor(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("doctor")
	shared := addConvergeFlags(flags)
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	p := loc.paths()
	run, flagErr := shared.convergence(p)
	if flagErr != nil {
		c.errOut.println("dotfiles doctor:", flagErr)
		return exitUsage
	}
	run.dryRun = true
	run.doctor = true
	left, err := c.converge(ctx, p, run)
	code := c.settle(left, err)
	return code
}

// leftover is what one apply or preview left for the owner.
type leftover struct {
	problems []string // one line each
	pending  int      // the changes a preview found waiting to be made
}

// settle reports the error of a run, if it has one, and returns the run's exit
// status.
func (c *cli) settle(left leftover, err error) int {
	if err != nil {
		code := c.fail(err)
		return code
	}
	// For a preview, pending changes are drift.
	if len(left.problems) > 0 || left.pending > 0 {
		return exitProblems
	}
	return exitOK
}

// oneLine joins the lines of text, so it stays one entry of a file that
// holds an entry per line.
func oneLine(text string) string {
	fields := strings.FieldsFunc(text, func(r rune) bool {
		isBreak := r == '\n' || r == '\r'
		return isBreak
	})
	joined := strings.Join(fields, "; ")
	return joined
}

// converge plans this machine and applies the plan, or with run.dryRun only
// works out what applying it would change. It prints what it did and what it
// left, which it also returns. A run that fails partway still reports and
// saves what it did, which the next run needs: an app setting's earlier
// value, a link it made.
func (c *cli) converge(ctx context.Context, p paths, run convergence) (leftover, error) {
	var left leftover
	read, err := loadPlan(ctx, p, run.gitTimeout)
	if err != nil {
		return left, err
	}
	pl := read.plan
	env := c.applyEnv(p, read.loaded.sources, run)
	report, next, runErr := apply.Run(ctx, pl, read.prev, env, run.dryRun)
	if !run.dryRun && next != nil {
		saveErr := next.Save(p.state)
		runErr = errors.Join(runErr, saveErr)
	}
	if report == nil {
		return left, runErr
	}

	verb := ""
	if run.dryRun {
		verb = "would "
		left.pending = len(report.Actions)
	}
	for _, a := range report.Actions {
		line := fmt.Sprintf("%s%-11s %s", verb, a.Kind, a.Path)
		if a.Detail != "" {
			line += " -> " + a.Detail
		}
		c.out.println(line)
	}
	problem := func(subject, detail string) {
		left.problems = append(left.problems, oneLine(subject+": "+detail))
		c.out.printf("problem     %s: %s\n", subject, detail)
	}
	for _, pr := range report.Problems {
		problem(pr.Path, pr.Detail)
	}
	if run.doctor {
		// Expected states, not problems; apply prints them only as it acts.
		for _, w := range report.Waiting {
			c.out.printf("waiting     %s: %s\n", w.Subject, w.Reason)
		}
		for _, pr := range pl.Prefs {
			c.out.printf("app-setting %s\n", describePref(pr))
		}
		for _, ig := range pl.IgnoredPrefs {
			c.out.printf("ignored     %s\n", describeIgnored(ig))
		}
		for _, source := range pl.Untracked {
			c.out.printf("waiting     %s: not installed until git tracks it; `git add` it, or ignore it\n", source)
		}
	}
	for _, id := range sortedKeys(pl.Held) {
		problem(id, "left as it is "+pl.Held[id])
	}
	xdg := os.Getenv("XDG_CONFIG_HOME")
	elsewhere := xdg != "" && filepath.Clean(xdg) != p.config
	if elsewhere {
		problem("XDG_CONFIG_HOME", fmt.Sprintf("it is %s, but dotfiles installs into %s, so git and zsh miss the shared configuration; unset it or set it to %s", xdg, p.config, p.config))
	}
	return left, runErr
}

// applyEnv describes this machine to apply: each root with the files git
// tracks in it, the app settings stores and, on macOS, the launchd domain.
func (c *cli) applyEnv(p paths, roots []plan.Root, run convergence) apply.Env {
	env := apply.Env{
		Home:     p.home,
		StowTree: filepath.Join(p.repo, retiredStowTree),
		Prefs:    run.stores,
		Checkpoint: func(s *apply.State) error {
			err := s.Save(p.state)
			return err
		},
		LeaveLaunchAgents: !run.launchAgents,
		Sudo:              run.sudo,
		Terminal:          run.terminal,
		HookOutput:        c.errOut.w,
		HookGrace:         run.hookGrace,
	}
	for _, root := range roots {
		env.Roots = append(env.Roots, apply.Root{Dir: root.Dir, Tracked: root.Files.Tracked})
	}
	if run.sudo {
		env.HookStdin = c.stdin
	}
	if runtime.GOOS == "darwin" && run.launchAgents {
		env.Launchd = launchd.New(run.launchctl, os.Getuid(), run.launchctlTimeout)
		// launchd names the job a process runs in; a terminal's is no LaunchAgent's label.
		env.Job = os.Getenv("XPC_SERVICE_NAME")
	}
	return env
}

// writeAttention keeps the problems an apply left, one per line, where a new
// terminal shows them; an unattended sync only logs them. It removes the file
// once there are none.
func writeAttention(path string, problems []string) error {
	if len(problems) == 0 {
		err := os.Remove(path)
		if err != nil && !errors.Is(err, fs.ErrNotExist) {
			err = fmt.Errorf("removing %s: %w", path, err)
			return err
		}
		return nil
	}
	err := os.MkdirAll(filepath.Dir(path), 0o700)
	if err != nil {
		err = fmt.Errorf("creating the state directory: %w", err)
		return err
	}
	err = atomicfile.Write(path, []byte(strings.Join(problems, "\n")+"\n"), 0o600)
	if err != nil {
		err = fmt.Errorf("writing %s: %w", path, err)
		return err
	}
	return nil
}

// splitList returns the non-empty, trimmed items of a comma-separated list.
func splitList(list string) []string {
	var items []string
	for _, item := range strings.Split(list, ",") {
		item = strings.TrimSpace(item)
		if item != "" {
			items = append(items, item)
		}
	}
	return items
}

// init writes the machine manifest. It checks the overlays are cloned, the
// profiles exist, and the features resolve with them, so a manifest it writes
// always loads.
func (c *cli) init(args []string) int {
	flags, loc := c.flagSet("init")
	profileList := flags.String("profiles", "", "comma-separated profiles, in order")
	overlayList := flags.String("overlays", "", "comma-separated overlays this machine belongs to")
	force := flags.Bool("force", false, "replace an existing machine manifest")
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	p := loc.paths()
	names := splitList(*profileList)
	overlays := splitList(*overlayList)
	if len(names) == 0 {
		c.errOut.println("dotfiles init: --profiles is required, such as --profiles base,dev")
		return exitUsage
	}
	_, err := os.Lstat(p.machine)
	if err == nil && !*force {
		c.errOut.printf("dotfiles init: %s exists; edit it, or pass --force to replace it\n", p.machine)
		return exitUsage
	}
	roots, err := p.roots(overlays)
	if err != nil {
		code := c.fail(err)
		return code
	}
	features, err := manifest.LoadFeatures(roots...)
	if err != nil {
		code := c.fail(err)
		return code
	}
	profiles, err := manifest.LoadProfiles(roots...)
	if err != nil {
		code := c.fail(err)
		return code
	}
	_, err = resolve.Resolve(features, profiles, &manifest.Machine{Overlays: overlays, Profiles: names}, runtime.GOOS)
	if err != nil {
		code := c.fail(err)
		return code
	}
	err = os.MkdirAll(filepath.Dir(p.machine), 0o700)
	if err != nil {
		code := c.fail(err)
		return code
	}
	err = atomicfile.Write(p.machine, manifest.MachineFile(overlays, names), 0o644)
	if err != nil {
		code := c.fail(err)
		return code
	}
	c.out.printf("wrote %s with overlays %v and profiles %v; run `dotfiles apply`\n", p.machine, overlays, names)
	return exitOK
}

// check loads the manifests and builds this machine's plan without reading
// or changing anything under $HOME. Sync runs an upstream checkout's own
// engine this way before merging it, so a merge never brings a layout this
// machine cannot install.
func (c *cli) check(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("check")
	gitTimeout := addGitTimeout(flags)
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	p := loc.paths()
	l, err := load(ctx, p, *gitTimeout)
	if err != nil {
		code := c.fail(err)
		return code
	}
	pl, err := l.plan(p, nil)
	if err != nil {
		code := c.fail(err)
		return code
	}
	for _, id := range sortedKeys(pl.Held) {
		c.out.printf("note: %s is left as it is %s\n", id, pl.Held[id])
	}
	for _, root := range l.roots[1:] {
		c.out.printf("overlay: %s at %s\n", root.Overlay, root.Dir)
	}
	for _, pr := range pl.Prefs {
		c.out.printf("app setting: %s\n", describePref(pr))
	}
	for _, ig := range pl.IgnoredPrefs {
		c.out.printf("note: %s\n", describeIgnored(ig))
	}
	for _, source := range pl.Untracked {
		c.out.printf("note: %s is not installed until git tracks it\n", source)
	}
	c.out.printf("ok: %d features plan for %s\n", len(pl.Enabled)-len(pl.Held), p.machine)
	return exitOK
}

// overlays prints the checkout directory of each overlay the machine
// manifest lists, one per line, cloned or not. sync.sh syncs them before
// apply reads them.
func (c *cli) overlays(args []string) int {
	flags, loc := c.flagSet("overlays")
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	p := loc.paths()
	machine, err := manifest.LoadMachine(p.machine)
	if err != nil {
		code := c.fail(err)
		return code
	}
	for _, name := range machine.Overlays {
		c.out.println(filepath.Join(p.overlays, name))
	}
	return exitOK
}

// forget drops the records of app settings waiting to be put back for an app
// that is gone for good, printing each earlier value.
func (c *cli) forget(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("forget")
	lockWait := flags.Duration("lock-wait", time.Minute, "how long to wait for another run to finish")
	gitTimeout := addGitTimeout(flags)
	parsed := c.parse(flags, args, true)
	if !parsed {
		return exitUsage
	}
	ids := flags.Args()
	if len(ids) == 0 {
		c.errOut.println("dotfiles forget: name the app settings to forget, such as muxy:appearance.dark_theme")
		return exitUsage
	}
	p := loc.paths()
	unlock, err := c.lock(ctx, p.lock, *lockWait)
	if err != nil {
		code := c.fail(err)
		return code
	}
	change := func(pl *plan.Plan, prev *apply.State) (*apply.Report, *apply.State, error) {
		report, next, forgetErr := apply.Forget(pl, prev, ids)
		return report, next, forgetErr
	}
	code := c.record(ctx, p, *gitTimeout, change)
	code = c.release(unlock, code)
	return code
}

// adopt copies local edits of managed copies and app settings into the
// repository and records them, so apply no longer reports drift.
func (c *cli) adopt(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("adopt")
	lockWait := flags.Duration("lock-wait", time.Minute, "how long to wait for another run to finish")
	gitTimeout := addGitTimeout(flags)
	appTimeout := flags.Duration("app-timeout", 15*time.Second, "how long one call to an app's settings command may take")
	parsed := c.parse(flags, args, true)
	if !parsed {
		return exitUsage
	}
	targets := flags.Args()
	if len(targets) == 0 {
		c.errOut.println("dotfiles adopt: name the managed copies or app settings to keep, such as ~/.config/htop/htoprc or muxy:appearance.dark_theme")
		return exitUsage
	}
	resolved := make([]string, len(targets))
	storeNames := prefs.Stores()
	for i, t := range targets {
		store, _, ok := strings.Cut(t, ":")
		if ok && slices.Contains(storeNames, store) {
			resolved[i] = t // an app setting, <store>:<key>
			continue
		}
		a, err := filepath.Abs(t)
		if err != nil {
			code := c.fail(err)
			return code
		}
		resolved[i] = a
	}
	p := loc.paths()
	stores := prefStores(p.home, os.Getenv("DOTFILES_MUXY_APP"), *appTimeout)
	unlock, err := c.lock(ctx, p.lock, *lockWait)
	if err != nil {
		code := c.fail(err)
		return code
	}
	change := func(pl *plan.Plan, prev *apply.State) (*apply.Report, *apply.State, error) {
		report, next, adoptErr := apply.Adopt(ctx, pl, prev, resolved, stores)
		return report, next, adoptErr
	}
	code := c.record(ctx, p, *gitTimeout, change)
	code = c.release(unlock, code)
	return code
}

// record makes one change to what dotfiles has recorded of this machine: it
// plans the machine, reads the saved state, runs change on them, saves the
// state change returns and prints what it did. Its caller holds the apply
// lock, so the plan and the state are the ones the change is saved against.
func (c *cli) record(ctx context.Context, p paths, gitTimeout time.Duration, change func(*plan.Plan, *apply.State) (*apply.Report, *apply.State, error)) int {
	read, err := loadPlan(ctx, p, gitTimeout)
	if err != nil {
		code := c.fail(err)
		return code
	}
	report, next, err := change(read.plan, read.prev)
	if err != nil {
		code := c.fail(err)
		return code
	}
	err = next.Save(p.state)
	if err != nil {
		code := c.fail(err)
		return code
	}
	for _, a := range report.Actions {
		c.out.printf("%-11s %s -> %s\n", a.Kind, a.Path, a.Detail)
	}
	return exitOK
}

// statusRoot is one checkout in the status report.
type statusRoot struct {
	Name   string `json:"name"`
	Dir    string `json:"dir"`
	Commit string `json:"commit,omitempty"`
	Dirty  bool   `json:"dirty"`
	Error  string `json:"error,omitempty"`
}

// statusFeature is one feature's decision in the status report.
type statusFeature struct {
	ID      string `json:"id"`
	Enabled bool   `json:"enabled"`
	Source  string `json:"source"`
	// Held is what an enabled feature that apply leaves as it is waits for.
	Held string `json:"held,omitempty"`
}

// statusPref is one app setting in the status report.
type statusPref struct {
	ID    string `json:"id"`
	Value any    `json:"value"`
	// SetBy is the feature that owns the setting, or "profile:<name>" or
	// "machine" when an override sets it.
	SetBy   string `json:"set_by"`
	Feature string `json:"feature"`
	Shared  any    `json:"shared"` // the feature's own value
	// origin is the override that sets the value, when one does.
	origin string
}

// statusReport is what status prints, as a table or as JSON.
type statusReport struct {
	Roots    []statusRoot    `json:"roots"`
	Features []statusFeature `json:"features"`
	Prefs    []statusPref    `json:"prefs"`
}

// status prints each root's commit and whether it has uncommitted changes,
// then every feature's decision and the layer that made it.
func (c *cli) status(ctx context.Context, args []string) int {
	flags, loc := c.flagSet("status")
	jsonOut := flags.Bool("json", false, "print JSON")
	gitTimeout := addGitTimeout(flags)
	parsed := c.parse(flags, args, false)
	if !parsed {
		return exitUsage
	}
	p := loc.paths()
	l, err := load(ctx, p, *gitTimeout)
	if err != nil {
		code := c.fail(err)
		return code
	}
	// A plan error is reported after the rest, which still helps find it.
	pl, planErr := l.plan(p, nil)
	held := l.result.Held(l.features)
	var report statusReport
	for _, root := range l.roots {
		row := statusRoot{Name: root.Overlay, Dir: root.Dir}
		if row.Name == "" {
			row.Name = "repository"
		}
		row.Commit, row.Dirty, err = gitState(ctx, root.Dir, *gitTimeout)
		if err != nil {
			row.Error = err.Error()
		}
		report.Roots = append(report.Roots, row)
	}
	for _, id := range sortedKeys(l.result.Decisions) {
		d := l.result.Decisions[id]
		report.Features = append(report.Features, statusFeature{ID: id, Enabled: d.Enabled, Source: d.Source, Held: held[id]})
	}
	if planErr == nil {
		for _, pr := range pl.Prefs {
			report.Prefs = append(report.Prefs, statusPref{ID: pr.ID(), Value: pr.Value, SetBy: pr.SetBy(),
				Feature: pr.Feature, Shared: pr.Shared, origin: pr.Origin})
		}
	}

	var encodeErr error
	if *jsonOut {
		enc := json.NewEncoder(c.out)
		enc.SetIndent("", "  ")
		encodeErr = enc.Encode(report)
	} else {
		c.statusTable(report)
	}
	if c.out.err != nil {
		return exitIO // run reports the write that failed
	}
	if encodeErr != nil {
		code := c.fail(encodeErr)
		return code
	}
	if planErr != nil {
		code := c.fail(planErr)
		return code
	}
	return exitOK
}

// statusTable prints the report as aligned columns.
func (c *cli) statusTable(report statusReport) {
	table := tabwriter.NewWriter(c.out, 0, 4, 2, ' ', 0)
	rows := &printer{w: table}
	rows.println("ROOT\tCOMMIT\tUNCOMMITTED\tDIRECTORY")
	for _, r := range report.Roots {
		commit := r.Commit
		if r.Error != "" {
			commit = "unknown: " + r.Error
		}
		rows.printf("%s\t%s\t%t\t%s\n", r.Name, commit, r.Dirty, r.Dir)
	}
	rows.println()
	rows.println("FEATURE\tENABLED\tDECIDED BY")
	for _, r := range report.Features {
		enabled := fmt.Sprint(r.Enabled)
		if r.Held != "" {
			enabled = "held " + r.Held
		}
		rows.printf("%s\t%s\t%s\n", r.ID, enabled, r.Source)
	}
	if len(report.Prefs) > 0 {
		rows.println()
		rows.println("APP SETTING\tVALUE\tSET BY")
		for _, pr := range report.Prefs {
			setBy := pr.SetBy
			if pr.origin != "" {
				setBy += fmt.Sprintf(" (%s shares %s)", pr.Feature, tomlValue(pr.Shared))
			}
			rows.printf("%s\t%s\t%s\n", pr.ID, tomlValue(pr.Value), setBy)
		}
	}
	// The table writes through c.out, which keeps a write that failed.
	err := table.Flush()
	c.out.keep(err)
}

// describePref says what value an app setting gets here and where it comes
// from: the feature that owns it, or the profile or machine manifest whose
// [prefs] table overrides the feature's value.
func describePref(pr plan.Pref) string {
	d := fmt.Sprintf("%s = %s, from %s", pr.ID(), tomlValue(pr.Value), pr.SetBy())
	if pr.Origin != "" {
		d += fmt.Sprintf(" (%s shares %s)", pr.Feature, tomlValue(pr.Shared))
	}
	return d
}

// describeIgnored says why a machine manifest override changes nothing here.
func describeIgnored(ig plan.IgnoredPref) string {
	ignored := fmt.Sprintf("%s: %s [prefs] sets it, but %s, which owns it, is off here, so it is ignored", ig.ID, ig.File, ig.Feature)
	return ignored
}

// tomlValue renders a setting value as a prefs file or [prefs] table writes it.
func tomlValue(v any) string {
	encoded, err := prefs.EncodeTOML(v)
	if err != nil {
		text := fmt.Sprint(v)
		return text
	}
	return encoded
}

// gitState returns the checkout's short commit and whether a tracked file has
// uncommitted changes.
func gitState(ctx context.Context, dir string, timeout time.Duration) (commit string, dirty bool, err error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	git := func(args ...string) (string, error) {
		cmd := exec.CommandContext(ctx, "git", append([]string{"-C", dir}, args...)...)
		var stderr bytes.Buffer
		cmd.Stderr = &stderr
		out, gitErr := cmd.Output()
		if gitErr != nil {
			gitErr = fmt.Errorf("git %s in %s: %w: %s", args[0], dir, gitErr, strings.TrimSpace(stderr.String()))
			return "", gitErr
		}
		printed := strings.TrimSpace(string(out))
		return printed, nil
	}
	commit, err = git("rev-parse", "--short", "HEAD")
	if err != nil {
		return "", false, err
	}
	changes, err := git("status", "--porcelain", "--untracked-files=no")
	if err != nil {
		return commit, false, err
	}
	dirty = changes != ""
	return commit, dirty, nil
}

func envOr(name, fallback string) string {
	value := os.Getenv(name)
	if value != "" {
		return value
	}
	return fallback
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}
