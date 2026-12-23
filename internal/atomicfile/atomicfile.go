// Package atomicfile replaces files so that a reader never sees a partial
// one and a crash leaves either the old file or the new one in place.
package atomicfile

import (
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
	defer os.Remove(name)
	_, err = tmp.Write(data)
	if err != nil {
		tmp.Close()
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	err = tmp.Chmod(mode)
	if err != nil {
		tmp.Close()
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	err = tmp.Sync()
	if err != nil {
		tmp.Close()
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	err = tmp.Close()
	if err != nil {
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	err = os.Rename(name, path)
	if err != nil {
		err = fmt.Errorf("write %s: %w", path, err)
		return err
	}
	err = syncDir(dir)
	return err
}
