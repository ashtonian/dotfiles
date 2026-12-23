//go:build windows

package apply

import (
	"context"
	"os/exec"
)

// Terminal is part of the Unix backends: Windows has no terminal to lend.
type Terminal struct{}

// OpenTerminal returns ErrNoTerminal.
func OpenTerminal() (*Terminal, error) {
	return nil, ErrNoTerminal
}

// Close does nothing.
func (t *Terminal) Close() error {
	return nil
}

// group is part of the Windows backend (rollout step 7); until then apply
// does not run on Windows, and a command runs as it is.
type group struct{}

func newGroup(_ *exec.Cmd, _ *Terminal) (*group, error) {
	job := &group{}
	return job, nil
}

func (g *group) end(_ context.Context) error {
	return nil
}

func (g *group) interrupted(_ error) bool {
	return false
}
