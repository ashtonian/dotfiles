//go:build !windows

package atomicfile

import (
	"errors"
	"fmt"
	"os"
)

// syncDir flushes a directory's entries, which the rename changed.
func syncDir(dir string) error {
	d, err := os.Open(dir)
	if err != nil {
		err = fmt.Errorf("sync %s: %w", dir, err)
		return err
	}
	syncErr := d.Sync()
	closeErr := d.Close()
	err = errors.Join(syncErr, closeErr)
	if err != nil {
		err = fmt.Errorf("sync %s: %w", dir, err)
		return err
	}
	return nil
}
