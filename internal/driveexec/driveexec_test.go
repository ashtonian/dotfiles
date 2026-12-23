//go:build darwin

package driveexec

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// launcher returns a Launcher running as the grant job's main program, whose build is a file
// holding build and whose mounted volumes are the ones given, with its output
// captured.
func launcher(t *testing.T, build string, volumes ...Volume) (*Launcher, *bytes.Buffer, *bytes.Buffer) {
	t.Helper()
	dir := t.TempDir()
	exe := filepath.Join(dir, "drive-exec")
	err := os.WriteFile(exe, []byte(build), 0o755)
	require.NoError(t, err)
	stdout := &bytes.Buffer{}
	stderr := &bytes.Buffer{}
	l := &Launcher{
		Exe:     exe,
		Record:  filepath.Join(dir, "granted"),
		Job:     GrantJob,
		Parent:  LaunchdPID,
		Volumes: func() ([]Volume, error) { return volumes, nil },
		ReadDir: ReadDir,
		Stdin:   strings.NewReader(""),
		Stdout:  stdout,
		Stderr:  stderr,
	}
	return l, stdout, stderr
}

// realDir returns a new temporary directory by its real path, as macOS gives
// a mount point: t.TempDir() is under /var, a link to /private/var.
func realDir(t *testing.T) string {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	require.NoError(t, err)
	return dir
}

// refusing reads directories as ReadDir does, except that macOS refuses the
// reads of dirs, as it does once someone clicks Don't Allow: no test can raise
// the real prompt.
func refusing(dirs ...string) func(string) error {
	read := func(dir string) error {
		if slices.Contains(dirs, dir) {
			err := &fs.PathError{Op: "open", Path: dir, Err: syscall.EPERM}
			return err
		}
		err := ReadDir(dir)
		return err
	}
	return read
}

func removable(path string) Volume {
	volume := Volume{Path: path, Kind: Removable, Proves: true}
	return volume
}

func sha(s string) string {
	sum := sha256.Sum256([]byte(s))
	hexSum := hex.EncodeToString(sum[:])
	return hexSum
}

// runs reports whether l starts a command.
func runs(t *testing.T, l *Launcher) bool {
	t.Helper()
	marker := filepath.Join(t.TempDir(), "ran")
	status := l.Run(t.Context(), []string{"/usr/bin/touch", marker})
	_, err := os.Stat(marker)
	started := err == nil
	if started {
		assert.Equal(t, 0, status)
	} else {
		assert.Equal(t, ExitNotGranted, status)
	}
	return started
}

func TestRunReturnsTheCommandsStatus(t *testing.T) {
	notExecutable := filepath.Join(t.TempDir(), "script")
	err := os.WriteFile(notExecutable, []byte("#!/bin/sh\n"), 0o644)
	require.NoError(t, err)

	tests := []struct {
		name string
		args []string
		want int
	}{
		{"exit status", []string{"/bin/sh", "-c", "exit 3"}, 3},
		{"success", []string{"/usr/bin/true"}, 0},
		{"ended by a signal", []string{"/bin/sh", "-c", "kill -KILL $$"}, 128 + int(syscall.SIGKILL)},
		{"not found", []string{"no-such-command-drive-exec-test"}, ExitNotFound},
		{"not executable", []string{notExecutable}, ExitCannotRun},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			l, _, _ := launcher(t, "build")
			assert.Equal(t, tt.want, l.Run(t.Context(), tt.args))
		})
	}
}

func TestRunPassesTheCommandsOutputThrough(t *testing.T) {
	l, stdout, stderr := launcher(t, "build")
	status := l.Run(t.Context(), []string{"/bin/sh", "-c", "echo out; echo err >&2"})
	assert.Equal(t, 0, status)
	assert.Equal(t, "out\n", stdout.String())
	assert.Equal(t, "err\n", stderr.String())
}

// launchd stops a job with SIGTERM to its main process alone, the launcher:
// the command must get it, and the launcher must wait for the command's exit.
func TestRunPassesStopSignalsOnAndWaitsForTheCommand(t *testing.T) {
	l, _, _ := launcher(t, "build")
	ready := filepath.Join(t.TempDir(), "ready")
	script := `trap 'sleep 0.2; exit 7' TERM; : > "$1"; while :; do sleep 0.05; done`
	statuses := make(chan int, 1)
	go func() {
		statuses <- l.Run(t.Context(), []string{"/bin/sh", "-c", script, "sh", ready})
	}()
	require.Eventually(t, func() bool {
		_, err := os.Stat(ready)
		exists := err == nil
		return exists
	}, 10*time.Second, 10*time.Millisecond)

	err := syscall.Kill(os.Getpid(), syscall.SIGTERM)
	require.NoError(t, err)
	select {
	case status := <-statuses:
		assert.Equal(t, 7, status)
	case <-time.After(10 * time.Second):
		t.Fatal("Run did not return after SIGTERM")
	}
}

func TestRunStartsNothingWhileAVolumeWithoutAGrantIsMounted(t *testing.T) {
	l, _, stderr := launcher(t, "build", removable("/Volumes/EXTERNAL"))
	assert.False(t, runs(t, l))
	assert.Contains(t, stderr.String(), "holds no grant for /Volumes/EXTERNAL (removable)")
	assert.Contains(t, stderr.String(), "dotfiles-drive-access grant")
}

func TestRunStartsWhileNoVolumeIsMounted(t *testing.T) {
	l, _, _ := launcher(t, "build")
	assert.True(t, runs(t, l))
}

func TestProbeRecordsTheBuildAndTheKindItRead(t *testing.T) {
	drive := realDir(t)
	l, stdout, _ := launcher(t, "build one", removable(drive))
	status := l.Probe([]string{filepath.Join(drive, ".")})
	require.Equal(t, 0, status)
	recorded, err := os.ReadFile(l.Record)
	require.NoError(t, err)
	assert.Equal(t, sha("build one")+"\nremovable\n", string(recorded))
	assert.Contains(t, stdout.String(), "holds the grant for removable volumes")
	assert.True(t, runs(t, l))
}

// Each kind of volume is a grant of its own: a removable-volume grant lets
// no job start while a network share is mounted, until it is granted too,
// and a later grant keeps the earlier one.
func TestEachKindOfVolumeNeedsItsOwnGrant(t *testing.T) {
	drive := realDir(t)
	share := realDir(t)
	l, _, stderr := launcher(t, "build", removable(drive), Volume{Path: share, Kind: Network, Proves: true})
	require.Equal(t, 0, l.Probe([]string{drive}))
	assert.False(t, runs(t, l))
	assert.Contains(t, stderr.String(), share+" (network)")

	require.Equal(t, 0, l.Probe([]string{share}))
	recorded, err := os.ReadFile(l.Record)
	require.NoError(t, err)
	assert.Equal(t, sha("build")+"\nnetwork\nremovable\n", string(recorded))
	assert.True(t, runs(t, l))
}

// A rebuild is a new program to macOS, so another build's grant grants nothing.
func TestAGrantRecordedForAnotherBuildGrantsNothing(t *testing.T) {
	drive := realDir(t)
	l, _, _ := launcher(t, "build one", removable(drive))
	require.Equal(t, 0, l.Probe([]string{drive}))
	err := os.WriteFile(l.Exe, []byte("build two"), 0o755)
	require.NoError(t, err)
	assert.False(t, runs(t, l))
}

// The probe's read can wait minutes for an answer; a rebuild in that time
// must not be recorded as granted.
func TestAProbeRecordsTheBuildItStartedAs(t *testing.T) {
	drive := realDir(t)
	l, _, _ := launcher(t, "build one", removable(drive))
	l.Volumes = func() ([]Volume, error) {
		// The answer arrives after a rebuild replaced the file.
		err := os.WriteFile(l.Exe, []byte("build two"), 0o755)
		require.NoError(t, err)
		volumes := []Volume{removable(drive)}
		return volumes, nil
	}
	require.Equal(t, 0, l.Probe([]string{drive}))
	recorded, err := os.ReadFile(l.Record)
	require.NoError(t, err)
	assert.True(t, strings.HasPrefix(string(recorded), sha("build one")+"\n"))
	assert.False(t, runs(t, l), "the rebuilt build has no grant")
}

// Run from a terminal, macOS judges the terminal's grant, so a read there
// proves nothing about the launcher's. Any parent can set XPC_SERVICE_NAME;
// only launchd is the parent of a job's main program.
func TestProbeRunsOnlyAsTheGrantJobsMainProgram(t *testing.T) {
	drive := realDir(t)
	tests := []struct {
		name   string
		job    string
		parent int
	}{
		{"a terminal", "application.com.googlecode.iterm2.1234", 4242},
		{"another job", "com.ashtonian.gitstead", LaunchdPID},
		{"the grant job's name set by a terminal", GrantJob, 4242},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			l, _, stderr := launcher(t, "build", removable(drive))
			l.Job = tt.job
			l.Parent = tt.parent
			assert.Equal(t, ExitUsage, l.Probe([]string{drive}))
			assert.NoFileExists(t, l.Record)
			assert.Contains(t, stderr.String(), "runs only as the main program of the launchd job "+GrantJob)
		})
	}
}

// A disk image, or a volume whose kind is unknown, may not be protected by
// macOS: reading it would record a grant nobody gave. They still keep an
// ungranted build from starting jobs, and grant lists only drives that prove.
func TestOnlyADriveMacOSProtectsCanShowTheGrant(t *testing.T) {
	image := Volume{Path: realDir(t), Kind: Removable, Note: "a disk image"}
	drive := realDir(t)
	l, stdout, stderr := launcher(t, "build", image, removable(drive))
	assert.Equal(t, ExitUsage, l.Probe([]string{image.Path}))
	assert.Contains(t, stderr.String(), "which macOS may not protect")
	assert.NoFileExists(t, l.Record)
	assert.False(t, runs(t, l))

	require.Equal(t, 0, l.ListDrives())
	assert.Equal(t, drive+"\n", stdout.String())
	stdout.Reset()
	require.Equal(t, 0, l.Probe([]string{drive}))
	assert.True(t, runs(t, l), "the removable grant covers the disk image too")
}

// What a volume grant cannot cover has to go, or be joined by a drive that
// can show the grant; telling the owner to run grant then would not help.
func TestTheAdviceFitsWhatAGrantCanCover(t *testing.T) {
	image := Volume{Path: "/Volumes/Installer", Kind: Removable, Note: "a disk image"}
	fuse := Volume{Path: "/Volumes/remote", Kind: Network, Note: "a macfuse mount"}
	drive := removable("/Volumes/EXTERNAL")
	tests := []struct {
		name      string
		volumes   []Volume
		uncovered string
	}{
		{"a disk image alone", []Volume{image}, "covers /Volumes/Installer (removable; a disk image): eject it"},
		{"a FUSE mount beside a drive", []Volume{drive, fuse}, "covers /Volumes/remote (network; a macfuse mount): eject it"},
		{"a disk image beside a drive", []Volume{image, drive}, ""},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			l, _, stderr := launcher(t, "build", tt.volumes...)
			assert.False(t, runs(t, l))
			if tt.uncovered == "" {
				assert.NotContains(t, stderr.String(), "No mounted drive can show")
				assert.Contains(t, stderr.String(), "run `dotfiles-drive-access grant` and click Allow")
				return
			}
			assert.Contains(t, stderr.String(), "No mounted drive can show a grant that "+tt.uncovered)
		})
	}
}

// Allow for one kind and Don't Allow for another keeps the first.
func TestAProbeKeepsWhatItReadBeforeARefusal(t *testing.T) {
	drive := realDir(t)
	share := realDir(t)
	l, _, _ := launcher(t, "build", removable(drive), Volume{Path: share, Kind: Network, Proves: true})
	l.ReadDir = refusing(share)

	assert.Equal(t, ExitNotGranted, l.Probe([]string{drive, share}))
	recorded, err := os.ReadFile(l.Record)
	require.NoError(t, err)
	assert.Equal(t, sha("build")+"\nremovable\n", string(recorded))
}

// A grant turned off in System Settings makes macOS refuse the probe's read.
// The record must not keep claiming it, or the check reports ok while every
// job's read of that kind of drive fails.
func TestARefusalWithdrawsTheGrantAnEarlierProbeRecorded(t *testing.T) {
	drive := realDir(t)
	share := realDir(t)
	l, stdout, stderr := launcher(t, "build", removable(drive), Volume{Path: share, Kind: Network, Proves: true})
	require.Equal(t, 0, l.Probe([]string{drive, share}))
	assert.True(t, runs(t, l))

	stdout.Reset()
	l.ReadDir = refusing(drive)
	assert.Equal(t, ExitNotGranted, l.Probe([]string{drive}))
	recorded, err := os.ReadFile(l.Record)
	require.NoError(t, err)
	assert.Equal(t, sha("build")+"\nnetwork\n", string(recorded))
	assert.Contains(t, stdout.String(), "no longer holds the grant for removable volumes")
	assert.Contains(t, stderr.String(), "this build has no removable-volume grant")
	assert.False(t, runs(t, l), "the jobs wait for the removable grant again")
}

func TestProbeMatchesALinkToADriveToTheDrive(t *testing.T) {
	drive := realDir(t)
	link := filepath.Join(t.TempDir(), "link")
	err := os.Symlink(drive, link)
	require.NoError(t, err)
	l, _, _ := launcher(t, "build", removable(drive))
	assert.Equal(t, 0, l.Probe([]string{link}))
}

func TestProbeReportsWhatKeptItFromReading(t *testing.T) {
	euid := os.Geteuid()
	if euid == 0 {
		t.Skip("root reads any directory")
	}
	drive := realDir(t)
	unreadable := filepath.Join(drive, "unreadable")
	err := os.Mkdir(unreadable, 0o000)
	require.NoError(t, err)
	t.Cleanup(func() { _ = os.Chmod(unreadable, 0o755) })

	tests := []struct {
		name   string
		dirs   []string
		want   int
		reason string
	}{
		{"refused by macOS", []string{drive}, ExitNotGranted, "this build has no removable-volume grant"},
		{"kept out by its permissions", []string{unreadable}, ExitNoInput, "which no grant changes"},
		{"missing", []string{filepath.Join(drive, "missing")}, ExitNoInput, "no such file or directory"},
		{"on no drive", []string{t.TempDir()}, ExitUsage, "is on no mounted drive"},
		{"beside a drive with its name as a prefix", []string{drive + "-other"}, ExitUsage, "is on no mounted drive"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			l, _, stderr := launcher(t, "build", removable(drive))
			l.ReadDir = refusing(drive)
			assert.Equal(t, tt.want, l.Probe(tt.dirs))
			assert.Contains(t, stderr.String(), tt.reason)
			assert.NoFileExists(t, l.Record)
		})
	}
}

func TestCheckReportsWhetherTheBuildsJobsStart(t *testing.T) {
	drive := realDir(t)
	tests := []struct {
		name    string
		granted bool
		volumes []Volume
		state   string
		detail  string
	}{
		{"granted", true, []Volume{removable(drive)}, "ok", "holds a grant for every mounted drive"},
		{"no grant and no drive", false, nil, "ok", "holds a grant for every mounted drive"},
		{"no grant and a drive", false, []Volume{removable(drive)}, "drift", drive + " (removable)"},
		{"a drive of unknown kind", false, []Volume{{Path: drive, Kind: Removable, Note: "its kind is unknown: x"}},
			"drift", "its kind is unknown: x"},
		{"a disk image", false, []Volume{{Path: drive, Kind: Removable, Note: "a disk image"}},
			"drift", drive + " (removable; a disk image)"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			l, stdout, _ := launcher(t, "build", tt.volumes...)
			if tt.granted {
				require.Equal(t, 0, l.Probe([]string{drive}))
				stdout.Reset()
			}
			require.Equal(t, 0, l.Check())
			var result checkResult
			err := json.Unmarshal(stdout.Bytes(), &result)
			require.NoError(t, err)
			assert.Equal(t, tt.state, result.State)
			assert.Contains(t, result.Detail, tt.detail)
		})
	}
}

func TestCheckReportsAnErrorWhenItCannotListTheVolumes(t *testing.T) {
	l, stdout, _ := launcher(t, "build")
	l.Volumes = func() ([]Volume, error) {
		err := errors.New("listing mounted volumes: broken")
		return nil, err
	}
	require.Equal(t, 0, l.Check())
	var result checkResult
	err := json.Unmarshal(stdout.Bytes(), &result)
	require.NoError(t, err)
	assert.Equal(t, "error", result.State)
}

func TestPlistValueReadsAString(t *testing.T) {
	document := []byte(`<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict><key>BusProtocol</key><string>Disk Image</string></dict></plist>`)
	text, element, err := plistValue(document, "BusProtocol")
	require.NoError(t, err)
	assert.Equal(t, "Disk Image", text)
	assert.Equal(t, "string", element)
}

func TestPlistBool(t *testing.T) {
	plist := func(body string) []byte {
		document := []byte(`<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>` + body + `</dict></plist>`)
		return document
	}
	tests := []struct {
		name    string
		body    string
		want    bool
		wantErr bool
	}{
		{"true", `<key>Internal</key><false/><key>RemovableMediaOrExternalDevice</key><true/>`, true, false},
		{"false", `<key>RemovableMediaOrExternalDevice</key><false/>`, false, false},
		{"after a nested dictionary holding the key",
			`<key>Nested</key><dict><key>RemovableMediaOrExternalDevice</key><true/></dict>` +
				`<key>RemovableMediaOrExternalDevice</key><false/>`, false, false},
		{"missing", `<key>Internal</key><true/>`, false, true},
		{"not a boolean", `<key>RemovableMediaOrExternalDevice</key><string>yes</string>`, false, true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := plistBool(plist(tt.body), "RemovableMediaOrExternalDevice")
			if tt.wantErr {
				assert.Error(t, err)
				return
			}
			require.NoError(t, err)
			assert.Equal(t, tt.want, got)
		})
	}
}

// The real mount table: whatever this Mac has mounted, only volumes under
// /Volumes can need a grant, and each has a kind.
func TestMountedVolumesListsOnlyVolumesUnderVolumes(t *testing.T) {
	volumes, err := MountedVolumes(context.Background())
	require.NoError(t, err)
	for _, volume := range volumes {
		assert.True(t, strings.HasPrefix(volume.Path, "/Volumes/"), volume.Path)
		assert.Contains(t, []string{Removable, Network}, volume.Kind)
	}
}
