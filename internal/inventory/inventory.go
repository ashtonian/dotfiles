// Package inventory lists the files of a features root that dotfiles may
// install: the ones git tracks. Two checkouts of one revision then install
// the same files, whatever else lies in either.
package inventory

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path"
	"path/filepath"
	"slices"
	"strings"
	"time"
)

// Files are the files of one root, as slash-separated paths relative to it.
type Files struct {
	tracked   []string // sorted
	untracked []string // sorted; neither tracked nor ignored
}

// New returns the inventory of a root with the given tracked files and the
// given files git neither tracks nor ignores.
func New(tracked, untracked []string) *Files {
	files := &Files{tracked: slices.Clone(tracked), untracked: slices.Clone(untracked)}
	slices.Sort(files.tracked)
	slices.Sort(files.untracked)
	return files
}

// Tracked reports whether rel, a path relative to the root, is a tracked
// file that is there.
func (f *Files) Tracked(rel string) bool {
	_, found := slices.BinarySearch(f.tracked, filepath.ToSlash(rel))
	return found
}

// Under returns the tracked files at or below rel, a path relative to the
// root, and the untracked ones git does not ignore.
func (f *Files) Under(rel string) (tracked, untracked []string) {
	at := path.Clean(filepath.ToSlash(rel))
	tracked = under(f.tracked, at)
	untracked = under(f.untracked, at)
	return tracked, untracked
}

// under returns the paths of sorted that are at, or inside the directory at.
func under(sorted []string, at string) []string {
	var found []string
	_, isFile := slices.BinarySearch(sorted, at)
	if isFile {
		found = append(found, at)
	}
	// A directory's files sort together, after the directory's own name.
	inside := at + "/"
	start, _ := slices.BinarySearch(sorted, inside)
	for _, name := range sorted[start:] {
		if !strings.HasPrefix(name, inside) {
			break
		}
		found = append(found, name)
	}
	return found
}

// Read lists the files of the root at dir. A git checkout gives the files in
// its index that are on disk, so a file counts from `git add` on, and reports
// the rest that it does not ignore. A directory that is no checkout, such as
// a commit exported with `git archive`, holds exactly its revision's files:
// all of them count. Listing a checkout takes at most timeout.
func Read(ctx context.Context, dir string, timeout time.Duration) (*Files, error) {
	_, err := os.Lstat(filepath.Join(dir, ".git"))
	if errors.Is(err, fs.ErrNotExist) {
		files, walkErr := walk(dir)
		return files, walkErr
	}
	if err != nil {
		err = fmt.Errorf("inspecting %s: %w", dir, err)
		return nil, err
	}
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	indexed, err := lsFiles(ctx, dir)
	if err != nil {
		return nil, err
	}
	// A tracked file deleted here and not yet committed is not there to install.
	deleted, err := lsFiles(ctx, dir, "--deleted")
	if err != nil {
		return nil, err
	}
	untracked, err := lsFiles(ctx, dir, "--others", "--exclude-standard")
	if err != nil {
		return nil, err
	}
	gone := make(map[string]bool, len(deleted))
	for _, name := range deleted {
		gone[name] = true
	}
	tracked := make([]string, 0, len(indexed))
	for _, name := range indexed {
		if !gone[name] {
			tracked = append(tracked, name)
		}
	}
	files := New(tracked, untracked)
	return files, nil
}

// lsFiles runs git ls-files in dir with args and returns the paths it prints.
func lsFiles(ctx context.Context, dir string, args ...string) ([]string, error) {
	command := append([]string{"-C", dir, "ls-files", "-z"}, args...)
	cmd := exec.CommandContext(ctx, "git", command...)
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	out, err := cmd.Output()
	if err != nil {
		err = fmt.Errorf("listing files in %s with git: %w: %s", dir, err, strings.TrimSpace(stderr.String()))
		return nil, err
	}
	var names []string
	for _, name := range strings.Split(string(out), "\x00") {
		if name != "" {
			names = append(names, name)
		}
	}
	return names, nil
}

// walk lists every file under dir as tracked.
func walk(dir string) (*Files, error) {
	// WalkDir does not descend into a root that is itself a link.
	top, err := filepath.EvalSymlinks(dir)
	if err != nil {
		err = fmt.Errorf("listing files in %s: %w", dir, err)
		return nil, err
	}
	var names []string
	err = filepath.WalkDir(top, func(at string, d fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if d.IsDir() {
			return nil
		}
		rel, relErr := filepath.Rel(top, at)
		if relErr != nil {
			return relErr
		}
		names = append(names, filepath.ToSlash(rel))
		return nil
	})
	if err != nil {
		err = fmt.Errorf("listing files in %s: %w", dir, err)
		return nil, err
	}
	files := New(names, nil)
	return files, nil
}
