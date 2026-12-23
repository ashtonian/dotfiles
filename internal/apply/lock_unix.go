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

// lockPoll is how often Lock looks again at a lock another run holds.
const lockPoll = 200 * time.Millisecond

// Lock holds an exclusive advisory lock on path until the returned unlock is
// called, so a scheduled run and a manual one never work on the machine at the
// same time. When another run holds the lock, Lock calls waiting once and then
// waits until ctx ends.
func Lock(ctx context.Context, path string, waiting func()) (func() error, error) {
	err := os.MkdirAll(filepath.Dir(path), 0o700)
	if err != nil {
		err = fmt.Errorf("create lock directory: %w", err)
		return nil, err
	}
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		err = fmt.Errorf("open lock %s: %w", path, err)
		return nil, err
	}
	fd := int(f.Fd())
	told := false
	for {
		err = syscall.Flock(fd, syscall.LOCK_EX|syscall.LOCK_NB)
		if err == nil {
			unlock := func() error {
				unlockErr := syscall.Flock(fd, syscall.LOCK_UN)
				closeErr := f.Close()
				joined := errors.Join(unlockErr, closeErr)
				return joined
			}
			return unlock, nil
		}
		if !errors.Is(err, syscall.EWOULDBLOCK) {
			closeErr := f.Close()
			err = fmt.Errorf("lock %s: %w", path, errors.Join(err, closeErr))
			return nil, err
		}
		if !told {
			waiting()
			told = true
		}
		select {
		case <-ctx.Done():
			closeErr := f.Close()
			err = fmt.Errorf("another dotfiles run holds %s: %w", path, errors.Join(ctx.Err(), closeErr))
			return nil, err
		case <-time.After(lockPoll):
		}
	}
}
