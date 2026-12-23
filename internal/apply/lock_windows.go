//go:build windows

package apply

import (
	"context"
	"errors"
)

// Lock is part of the Windows backend (rollout step 7). Until then apply
// refuses to run on Windows rather than run unlocked.
func Lock(_ context.Context, _ string, _ func()) (func() error, error) {
	err := errors.New("dotfiles apply does not support Windows yet")
	return nil, err
}
