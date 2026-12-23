//go:build darwin

// Package driveexec runs a launchd job's command as the child of one program
// that holds macOS's grants to read drives, so every job that touches one
// needs those grants once, whatever it runs.
//
// macOS decides a job's access to a removable or network volume by its
// responsible process: the program launchd started, which its children
// inherit. Homebrew builds are ad-hoc signed, so each upgrade of the program a
// job starts is a new program to macOS, and the job's next access raises a
// prompt on the screen. While one such prompt waits for an answer, every other
// privacy check on the Mac waits behind it: reads of a drive fail after about
// 20 seconds with EINTR, whichever program makes them. The launcher is built
// from this repository and rebuilt only when its own source changes, so its
// grants outlive upgrades; and a build starts no job while a volume it holds
// no grant for is mounted, so no job raises that prompt with nobody at the
// screen.
//
// The package imports only the standard library: dotfiles-drive-access
// rebuilds the launcher, which macOS then sees as a new program, only when this
// package or cmd/drive-exec changes.
package driveexec

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
)

// Exit statuses of the launcher itself, from sysexits(3) and the shell's
// conventions for a command that cannot run.
const (
	ExitUsage      = 64
	ExitNoInput    = 66
	ExitIOError    = 74
	ExitNotGranted = 77 // EX_NOPERM
	ExitCannotRun  = 126
	ExitNotFound   = 127
)

// Kinds of volume, each its own grant in macOS's privacy settings.
const (
	// Removable is a volume on removable media or an external device, disk
	// images included (kTCCServiceSystemPolicyRemovableVolumes).
	Removable = "removable"
	// Network is a network share (kTCCServiceSystemPolicyNetworkVolumes).
	Network = "network"
)

// GrantJob is the launchd label of the job `dotfiles-drive-access grant`
// starts. A probe records a grant only as that job's main program, which
// launchd starts as its own child: run any other way, macOS judges the program
// that started it, such as a terminal, and a read proves nothing about the
// launcher's own grant.
const GrantJob = "com.ashtonian.drive-access-grant"

// LaunchdPID is launchd's process id, the parent of every job's main program.
const LaunchdPID = 1

// forwarded returns the signals the launcher passes on to its command.
// launchd stops a job with SIGTERM to the launcher alone.
func forwarded() []os.Signal {
	signals := []os.Signal{syscall.SIGTERM, syscall.SIGHUP, syscall.SIGINT, syscall.SIGQUIT,
		syscall.SIGUSR1, syscall.SIGUSR2}
	return signals
}

// Volume is a mounted volume that a job reads only with a grant.
type Volume struct {
	Path string
	Kind string
	// Note says what is uncertain about the volume, such as a kind that
	// could not be told, or that it is a disk image.
	Note string
	// Proves reports whether reading the volume shows that its kind's grant
	// is held: true for a network share and a physical drive, false for a
	// disk image or a volume of unknown kind, which macOS may not protect.
	Proves bool
}

func (v Volume) String() string {
	described := v.Path + " (" + v.Kind
	if v.Note != "" {
		described += "; " + v.Note
	}
	described += ")"
	return described
}

// Launcher is one installed build of the launcher.
type Launcher struct {
	// Exe is the launcher's executable: the program macOS checks.
	Exe string
	// Record names the build that holds grants, and the kinds of volume
	// granted to it.
	Record string
	// Job is the launchd job this process runs as (XPC_SERVICE_NAME), and
	// Parent its parent's process id: a job's main program is launchd's child.
	Job    string
	Parent int
	// Volumes returns the mounted volumes a job needs a grant for
	// (MountedVolumes).
	Volumes func() ([]Volume, error)
	// ReadDir reads a directory the way a job does, the access macOS
	// decides (ReadDir).
	ReadDir func(dir string) error
	Stdin   io.Reader
	Stdout  io.Writer
	Stderr  io.Writer
}

// checkResult is a feature check's result (manifest.Check).
type checkResult struct {
	State  string `json:"state"`
	Detail string `json:"detail"`
}

// Run starts args[0] with the rest of args, passes stop signals on to it, and
// returns its exit status, or 128+n when signal n ended it. While a volume
// this build holds no grant for is mounted, it starts nothing. The command is
// killed if ctx ends before it does.
func (l Launcher) Run(ctx context.Context, args []string) int {
	blocking, provable, err := l.ungranted()
	if err != nil {
		l.report("not starting %s: %v", args[0], err)
		return ExitIOError
	}
	if len(blocking) > 0 {
		reason := notGranted(l.Exe, blocking, provable)
		l.report("not starting %s: %s", args[0], reason)
		return ExitNotGranted
	}

	cmd := exec.CommandContext(ctx, args[0], args[1:]...)
	cmd.Stdin = l.Stdin
	cmd.Stdout = l.Stdout
	cmd.Stderr = l.Stderr
	// Registered before the start, so a stop that arrives in between still
	// reaches the command instead of ending the launcher without it.
	passed := forwarded()
	signals := make(chan os.Signal, len(passed))
	signal.Notify(signals, passed...)
	err = cmd.Start()
	if err != nil {
		signal.Stop(signals)
		l.report("starting %s: %v", args[0], err)
		if errors.Is(err, exec.ErrNotFound) || errors.Is(err, fs.ErrNotExist) {
			return ExitNotFound
		}
		return ExitCannotRun
	}

	done := make(chan struct{})
	go func() {
		defer close(done)
		for sig := range signals {
			if terminalDelivers(sig) {
				continue
			}
			// The command may have exited already; nothing is left to stop.
			_ = cmd.Process.Signal(sig)
		}
	}()
	waitErr := cmd.Wait()
	signal.Stop(signals)
	close(signals)
	<-done

	var exitErr *exec.ExitError
	if waitErr != nil && !errors.As(waitErr, &exitErr) {
		l.report("waiting for %s: %v", args[0], waitErr)
		return ExitIOError
	}
	status := exitStatus(cmd.ProcessState)
	return status
}

// Probe reads each of dirs, which must be on mounted drives that can show a
// grant (Volume.Proves), as this process and records this build as holding
// the grant for the kinds it could read, also when a later one is refused. A
// kind macOS refuses is withdrawn from the record. It must run as the grant
// job's main program (GrantJob): the read is then the job's own, macOS asks on
// the screen, and the read waits for the answer.
func (l Launcher) Probe(dirs []string) int {
	if l.Job != GrantJob || l.Parent != LaunchdPID {
		l.report("--probe runs only as the main program of the launchd job %s, which "+
			"`dotfiles-drive-access grant` starts; run any other way, macOS judges the program that started it, "+
			"not drive-exec", GrantJob)
		return ExitUsage
	}
	// The build this process is, taken before a read that may wait minutes
	// for an answer while a rebuild replaces the file.
	build, err := l.build()
	if err != nil {
		l.report("%v", err)
		return ExitIOError
	}
	volumes, err := l.Volumes()
	if err != nil {
		l.report("%v", err)
		return ExitIOError
	}
	recorded, err := l.grantedKinds(build)
	if err != nil {
		l.report("%v", err)
		return ExitIOError
	}

	status := 0
	var read []string
	var readKinds []string
	refused := ""
	for _, dir := range dirs {
		volume, found := volumeOf(dir, volumes)
		if !found {
			mounted := describe(volumes)
			l.report("%s is on no mounted drive (%s)", dir, mounted)
			status = ExitUsage
			break
		}
		if !volume.Proves {
			l.report("%s is on %s, which macOS may not protect, so reading it shows "+
				"no grant; read a drive the jobs use", dir, volume)
			status = ExitUsage
			break
		}
		err = l.ReadDir(dir)
		// macOS refuses a read it decides against with EPERM. EACCES is the
		// directory's own permissions, which no grant changes.
		if errors.Is(err, syscall.EPERM) {
			l.report("reading %s: %v; this build has no %s-volume grant", dir, err, volume.Kind)
			refused = volume.Kind
			status = ExitNotGranted
			break
		}
		if errors.Is(err, syscall.EACCES) {
			l.report("reading %s: %v; its permissions keep this user out, which no grant "+
				"changes: name a directory on the drive that this user can read", dir, err)
			status = ExitNoInput
			break
		}
		if errors.Is(err, fs.ErrNotExist) {
			l.report("reading %s: %v", dir, err)
			status = ExitNoInput
			break
		}
		if err != nil {
			l.report("reading %s: %v", dir, err)
			status = ExitIOError
			break
		}
		readKinds = append(readKinds, volume.Kind)
		read = append(read, dir)
	}

	// What was read stays granted even when a later directory was refused. A
	// kind macOS refuses is granted no longer, whatever an earlier probe read,
	// so its jobs wait for a grant instead of failing on every read.
	withdrawn := refused != "" && slices.Contains(recorded, refused) && !slices.Contains(readKinds, refused)
	if len(read) == 0 && !withdrawn {
		return status
	}
	kinds := slices.Concat(recorded, readKinds)
	if withdrawn {
		kinds = slices.DeleteFunc(kinds, func(kind string) bool {
			isRefused := kind == refused
			return isRefused
		})
	}
	slices.Sort(kinds)
	kinds = slices.Compact(kinds)
	lines := append([]string{build}, kinds...)
	record := strings.Join(lines, "\n") + "\n"
	err = writeAtomically(l.Record, []byte(record))
	if err != nil {
		l.report("recording the grant: %v", err)
		return ExitIOError
	}
	var results []string
	if withdrawn {
		results = append(results, fmt.Sprintf("build %s no longer holds the grant for %s volumes", build[:12], refused))
	}
	if len(read) > 0 {
		readList := strings.Join(read, ", ")
		kindList := strings.Join(kinds, " and ")
		results = append(results, fmt.Sprintf("read %s; build %s holds the grant for %s volumes", readList, build[:12], kindList))
	}
	for _, result := range results {
		_, err = fmt.Fprintln(l.Stdout, "drive-exec:", result)
		if err != nil {
			l.report("writing the result: %v", err)
			return ExitIOError
		}
	}
	return status
}

// Check prints this build's feature check result (manifest.Check): ok while
// no volume it holds no grant for is mounted, drift while its jobs wait for a
// grant. It always exits 0, as a check that produced a result must.
func (l Launcher) Check() int {
	result := l.checkResult()
	err := json.NewEncoder(l.Stdout).Encode(result)
	if err != nil {
		l.report("writing the check result: %v", err)
		return ExitIOError
	}
	return 0
}

// ListDrives prints the mounted drives a grant can be shown on (Volume.Proves),
// one a line: the ones `dotfiles-drive-access grant` probes.
func (l Launcher) ListDrives() int {
	volumes, err := l.Volumes()
	if err != nil {
		l.report("%v", err)
		return ExitIOError
	}
	for _, volume := range volumes {
		if !volume.Proves {
			continue
		}
		_, err = fmt.Fprintln(l.Stdout, volume.Path)
		if err != nil {
			l.report("listing the drives: %v", err)
			return ExitIOError
		}
	}
	return 0
}

// report writes a line about the launcher itself to its standard error. One
// that cannot be written there has nowhere else to go.
func (l Launcher) report(format string, args ...any) {
	message := fmt.Sprintf(format, args...)
	_, _ = fmt.Fprintln(l.Stderr, "drive-exec:", message)
}

func (l Launcher) checkResult() checkResult {
	blocking, provable, err := l.ungranted()
	if err != nil {
		result := checkResult{State: "error", Detail: err.Error()}
		return result
	}
	if len(blocking) > 0 {
		reason := notGranted(l.Exe, blocking, provable)
		result := checkResult{State: "drift", Detail: reason}
		return result
	}
	result := checkResult{State: "ok", Detail: l.Exe + " holds a grant for every mounted drive, so its jobs start"}
	return result
}

// ungranted returns the mounted volumes this build holds no grant for, which
// keep it from starting a job, and the kinds a mounted drive could show a
// grant for.
func (l Launcher) ungranted() ([]Volume, []string, error) {
	build, err := l.build()
	if err != nil {
		return nil, nil, err
	}
	kinds, err := l.grantedKinds(build)
	if err != nil {
		return nil, nil, err
	}
	volumes, err := l.Volumes()
	if err != nil {
		return nil, nil, err
	}
	var blocking []Volume
	var provable []string
	for _, volume := range volumes {
		if volume.Proves {
			provable = append(provable, volume.Kind)
		}
		if !slices.Contains(kinds, volume.Kind) {
			blocking = append(blocking, volume)
		}
	}
	return blocking, provable, nil
}

// grantedKinds returns the kinds of volume the record grants to build. A
// rebuild is a new program to macOS, so another build's record grants
// nothing.
func (l Launcher) grantedKinds(build string) ([]string, error) {
	recorded, err := os.ReadFile(l.Record)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		err = fmt.Errorf("reading the grant record: %w", err)
		return nil, err
	}
	scanner := bufio.NewScanner(bytes.NewReader(recorded))
	if !scanner.Scan() {
		return nil, nil
	}
	recordedBuild := scanner.Text()
	if recordedBuild != build {
		return nil, nil
	}
	var kinds []string
	for scanner.Scan() {
		kind := strings.TrimSpace(scanner.Text())
		if kind == Removable || kind == Network {
			kinds = append(kinds, kind)
		}
	}
	return kinds, nil
}

// build returns the SHA-256 of the launcher's executable, in hex.
func (l Launcher) build() (string, error) {
	data, err := os.ReadFile(l.Exe)
	if err != nil {
		err = fmt.Errorf("reading the launcher's executable: %w", err)
		return "", err
	}
	sum := sha256.Sum256(data)
	build := hex.EncodeToString(sum[:])
	return build, nil
}

// notGranted says why a build starts no job while blocking is mounted, and
// what to do. A volume grant cannot cover, one whose kind no mounted drive can
// show a grant for (provable), has to be ejected or joined by such a drive.
func notGranted(exe string, blocking []Volume, provable []string) string {
	var uncovered []Volume
	for _, volume := range blocking {
		if !slices.Contains(provable, volume.Kind) {
			uncovered = append(uncovered, volume)
		}
	}
	advice := "At this Mac's screen, run `dotfiles-drive-access grant` and click Allow"
	if len(uncovered) > 0 {
		uncoveredList := describe(uncovered)
		advice = fmt.Sprintf("No mounted drive can show a grant that covers %s: eject it, or attach a drive "+
			"the jobs use and, at this Mac's screen, run `dotfiles-drive-access grant` and click Allow",
			uncoveredList)
	}
	blockingList := describe(blocking)
	detail := fmt.Sprintf("%s holds no grant for %s, so its jobs do not start: a job that reads it would raise "+
		"a privacy prompt, and until someone answers it every privacy check on this Mac waits. %s",
		exe, blockingList, advice)
	return detail
}

func describe(volumes []Volume) string {
	if len(volumes) == 0 {
		return "none mounted"
	}
	described := make([]string, 0, len(volumes))
	for _, volume := range volumes {
		described = append(described, volume.String())
	}
	joined := strings.Join(described, ", ")
	return joined
}

// volumeOf returns the volume dir is on: the one with the longest mount
// point that is dir, with its links followed, or holds it. Mount points are
// real paths already, and looking one up could wait on a share that does
// not answer.
func volumeOf(dir string, volumes []Volume) (Volume, bool) {
	clean := resolved(dir)
	var best Volume
	found := false
	for _, volume := range volumes {
		root := filepath.Clean(volume.Path)
		inside := clean == root || strings.HasPrefix(clean, root+"/")
		if inside && len(root) > len(best.Path) {
			best = volume
			best.Path = root
			found = true
		}
	}
	return best, found
}

// resolved returns path with the symbolic links of its longest existing
// prefix followed, so a link to a drive is matched to the drive, and a
// missing directory on it still is. Looking up links reads no file's
// contents, which is what macOS asks about.
func resolved(path string) string {
	existing := filepath.Clean(path)
	rest := ""
	for {
		target, err := filepath.EvalSymlinks(existing)
		if err == nil {
			joined := filepath.Join(target, rest)
			return joined
		}
		parent := filepath.Dir(existing)
		if parent == existing {
			clean := filepath.Clean(path)
			return clean
		}
		rest = filepath.Join(filepath.Base(existing), rest)
		existing = parent
	}
}

// ReadDir opens dir and reads one entry: the access macOS decides.
func ReadDir(dir string) error {
	f, err := os.Open(dir)
	if err != nil {
		return err
	}
	_, readErr := f.Readdirnames(1)
	if errors.Is(readErr, io.EOF) {
		readErr = nil
	}
	closeErr := f.Close()
	err = errors.Join(readErr, closeErr)
	return err
}

// exitStatus is a finished command's status as a shell reports it.
func exitStatus(state *os.ProcessState) int {
	ws, ok := state.Sys().(syscall.WaitStatus)
	if ok && ws.Signaled() {
		status := 128 + int(ws.Signal())
		return status
	}
	status := state.ExitCode()
	return status
}

// writeAtomically replaces path with data, so a reader sees the old record or
// the new one.
func writeAtomically(path string, data []byte) error {
	dir := filepath.Dir(path)
	pattern := "." + filepath.Base(path) + ".*"
	tmp, err := os.CreateTemp(dir, pattern)
	if err != nil {
		return err
	}
	_, writeErr := tmp.Write(data)
	// On disk before the rename, so a crash cannot leave an empty record.
	syncErr := tmp.Sync()
	closeErr := tmp.Close()
	err = errors.Join(writeErr, syncErr, closeErr)
	if err == nil {
		err = os.Rename(tmp.Name(), path)
	}
	if err != nil {
		removeErr := os.Remove(tmp.Name())
		err = errors.Join(err, removeErr)
	}
	return err
}
