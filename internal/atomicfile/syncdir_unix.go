//go:build !windows

package atomicfile

import (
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
	defer d.Close()
	err = d.Sync()
	if err != nil {
		err = fmt.Errorf("sync %s: %w", dir, err)
		return err
	}
	return nil
}
