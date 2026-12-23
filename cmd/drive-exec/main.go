//go:build darwin

// Command drive-exec runs a launchd job's command as the child of one program
// that holds macOS's grants to read drives, so the job's reads of a drive need
// no grant of their own (internal/driveexec; the feature macos.drive-access
// installs it, docs/OPERATIONS.md).
//
// Usage:
//
//	drive-exec [--] COMMAND [ARG...]  run COMMAND; while a drive this build holds no grant
//	                                  for is mounted, start nothing
//	drive-exec --probe DIR...         as the grant job only: read each DIR, waiting for the
//	                                  privacy prompt's answer, and record the grant
//	drive-exec --check                print the feature check result (manifest.Check)
//	drive-exec --drives               list the mounted drives a grant can be shown on
//
// The grant record is the file granted beside the executable. --probe runs
// only as the grant job's main program: XPC_SERVICE_NAME names the job, which
// any parent could set, and the parent must be launchd, which only a launchd
// job's main program has. DRIVE_EXEC_DRIVES, when set, lists the mounted
// drives instead of asking the system: physical removable volumes,
// colon-separated. Tests set it; a drive-exec launchd started ignores it, so
// no environment a job inherits can start it beside a drive without a grant,
// or have a probe record one.
//
// Exit status: COMMAND's own, or 128+n when signal n ended it; 64 usage, or
// --probe outside the grant job or of a directory on no drive; 66 DIR does not
// exist, or its permissions keep this user out; 74 an I/O failure; 77 no grant
// (a drive is mounted, or macOS refused --probe's read); 126 COMMAND cannot
// run; 127 COMMAND was not found.
package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"

	"github.com/ashtonian/dotfiles/internal/driveexec"
)

const usage = "usage: drive-exec [--] COMMAND [ARG...] | --probe DIR... | --check | --drives"

func main() {
	status := run(os.Args[1:])
	os.Exit(status)
}

func run(args []string) int {
	exe, err := os.Executable()
	if err != nil {
		fmt.Fprintln(os.Stderr, "drive-exec: finding its own executable:", err)
		return driveexec.ExitIOError
	}
	exe, err = filepath.EvalSymlinks(exe)
	if err != nil {
		fmt.Fprintln(os.Stderr, "drive-exec: finding its own executable:", err)
		return driveexec.ExitIOError
	}
	parent := os.Getppid()
	ctx := context.Background()
	volumes := func() ([]driveexec.Volume, error) {
		mounted, mountErr := driveexec.MountedVolumes(ctx)
		return mounted, mountErr
	}
	listed, ok := os.LookupEnv("DRIVE_EXEC_DRIVES")
	if ok && parent != driveexec.LaunchdPID {
		volumes = func() ([]driveexec.Volume, error) {
			listedVolumes := listedDrives(listed)
			return listedVolumes, nil
		}
	}
	exeDir := filepath.Dir(exe)
	record := filepath.Join(exeDir, "granted")
	job := os.Getenv("XPC_SERVICE_NAME")
	launcher := driveexec.Launcher{
		Exe:     exe,
		Record:  record,
		Job:     job,
		Parent:  parent,
		Volumes: volumes,
		ReadDir: driveexec.ReadDir,
		Stdin:   os.Stdin,
		Stdout:  os.Stdout,
		Stderr:  os.Stderr,
	}

	if len(args) == 0 {
		fmt.Fprintln(os.Stderr, usage)
		return driveexec.ExitUsage
	}
	var status int
	switch args[0] {
	case "--probe":
		if len(args) < 2 {
			fmt.Fprintln(os.Stderr, usage)
			return driveexec.ExitUsage
		}
		status = launcher.Probe(args[1:])
	case "--check":
		if len(args) != 1 {
			fmt.Fprintln(os.Stderr, usage)
			return driveexec.ExitUsage
		}
		status = launcher.Check()
	case "--drives":
		if len(args) != 1 {
			fmt.Fprintln(os.Stderr, usage)
			return driveexec.ExitUsage
		}
		status = launcher.ListDrives()
	default:
		command := args
		if args[0] == "--" {
			command = args[1:]
		}
		if len(command) == 0 {
			fmt.Fprintln(os.Stderr, usage)
			return driveexec.ExitUsage
		}
		status = launcher.Run(ctx, command)
	}
	return status
}

// listedDrives makes physical removable volumes of DRIVE_EXEC_DRIVES's paths,
// with their links followed as a mount point's are, dropping empty entries.
func listedDrives(listed string) []driveexec.Volume {
	var volumes []driveexec.Volume
	for _, path := range filepath.SplitList(listed) {
		if path == "" {
			continue
		}
		target, err := filepath.EvalSymlinks(path)
		if err != nil {
			target = path
		}
		volumes = append(volumes, driveexec.Volume{Path: target, Kind: driveexec.Removable, Proves: true})
	}
	return volumes
}
