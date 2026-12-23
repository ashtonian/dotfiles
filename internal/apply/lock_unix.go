//go:build unix

package apply

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"time"
)

// Lock holds an exclusive advisory lock on path until Unlock, so a scheduled
// run and a manual one never apply at the same time. It waits until ctx ends.
func Lock(ctx context.Context, path string) (unlock func() error, err error) {
	mkdirAllErr := os.MkdirAll(filepath.Dir(path), 0o700)
	if mkdirAllErr != nil {
		err = fmt.Errorf("create lock directory: %w", mkdirAllErr)
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		err = fmt.Errorf("open lock %s: %w", path, err)
		return nil, err
	}
	for {
		err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			unlock = func() error {
				defer f.Close()
				flockErr := syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
				return flockErr
			}
			return unlock, nil
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) {
			f.Close()
			err = fmt.Errorf("lock %s: %w", path, err)
			return nil, err
		}
		select {
		case <-ctx.Done():
			f.Close()
			err = fmt.Errorf("another dotfiles apply holds %s: %w", path, ctx.Err())
			return nil, err
		case <-time.After(200 * time.Millisecond):
		}
	}
}
