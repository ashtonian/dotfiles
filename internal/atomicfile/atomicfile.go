// Package atomicfile replaces files so that a reader never sees a partial
// one and a crash leaves either the old file or the new one in place.
package atomicfile

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
)

// Write writes data beside path and renames it into place with mode. The new
// file's data reaches the disk before the rename, and the rename before Write
// returns, so a crash never leaves an empty or partial file at path.
func Write(path string, data []byte, mode fs.FileMode) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, "."+filepath.Base(path)+".dotfiles-*")
	if err != nil {
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	name := tmp.Name()
	err = fill(tmp, data, mode)
	if err == nil {
		err = os.Rename(name, path)
	}
	if err != nil {
		// The temporary file never became path, so it is this call's to remove.
		removeErr := os.Remove(name)
		err = fmt.Errorf("write %s: %w", path, errors.Join(err, removeErr))
		return err
	}
	err = syncDir(dir)
	return err
}

// fill writes data to tmp with mode, flushes it to disk and closes it.
func fill(tmp *os.File, data []byte, mode fs.FileMode) error {
	_, err := tmp.Write(data)
	if err == nil {
		err = tmp.Chmod(mode)
	}
	if err == nil {
		err = tmp.Sync()
	}
	closeErr := tmp.Close()
	err = errors.Join(err, closeErr)
	return err
}
