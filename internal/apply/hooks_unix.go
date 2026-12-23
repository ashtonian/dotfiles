//go:build unix

package apply

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"syscall"

	"golang.org/x/sys/unix"
	"golang.org/x/term"
)

// Terminal is the terminal the run was started from. A hook that needs the
// owner (hooks.sudo) borrows it while it runs, as a shell's foreground
// command does: sudo can then prompt on it, and Ctrl-C reaches the hook.
type Terminal struct {
	file *os.File
	fd   int
}

// OpenTerminal opens the process's controlling terminal, or returns
// ErrNoTerminal. From then on the process ignores SIGTTOU, and so does
// everything it starts: taking the terminal back from a hook changes the
// terminal from the background, which stops a process that does not ignore
// that signal, and os/signal cannot restore the default afterwards.
func OpenTerminal() (*Terminal, error) {
	file, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	if err != nil {
		err = fmt.Errorf("%w: %w", ErrNoTerminal, err)
		return nil, err
	}
	signal.Ignore(syscall.SIGTTOU)
	terminal := &Terminal{file: file, fd: int(file.Fd())}
	return terminal, nil
}

// Close gives up the terminal. The process goes on ignoring SIGTTOU.
func (t *Terminal) Close() error {
	err := t.file.Close()
	return err
}

// loan is a terminal lent to a command; the zero loan lent nothing.
type loan struct {
	terminal *Terminal
	owner    int         // the process group the terminal goes back to
	modes    *term.State // the terminal's modes before the loan
}

// lend makes cmd the terminal's foreground job from its start, when this
// process is that job now. A run in the background has no terminal to give,
// and neither has one without a terminal.
func (t *Terminal) lend(cmd *exec.Cmd) (loan, error) {
	none := loan{}
	if t == nil {
		return none, nil
	}
	owner := unix.Getpgrp()
	foreground, err := unix.IoctlGetInt(t.fd, unix.TIOCGPGRP)
	if err != nil {
		err = fmt.Errorf("reading the terminal's foreground job: %w", err)
		return none, err
	}
	if foreground != owner {
		return none, nil
	}
	modes, err := term.GetState(t.fd)
	if err != nil {
		err = fmt.Errorf("reading the terminal's modes: %w", err)
		return none, err
	}
	// The child takes the terminal itself, before it runs the command.
	cmd.SysProcAttr.Foreground = true
	cmd.SysProcAttr.Ctty = t.fd
	lent := loan{terminal: t, owner: owner, modes: modes}
	return lent, nil
}

// takeBack makes this process the terminal's foreground job again and puts
// the terminal's modes back: a prompt that was killed leaves echo off.
func (l loan) takeBack() error {
	if l.terminal == nil {
		return nil
	}
	err := unix.IoctlSetPointerInt(l.terminal.fd, unix.TIOCSPGRP, l.owner)
	if err != nil {
		err = fmt.Errorf("taking the terminal back: %w", err)
		return err
	}
	err = term.Restore(l.terminal.fd, l.modes)
	if err != nil {
		err = fmt.Errorf("restoring the terminal's modes: %w", err)
		return err
	}
	return nil
}

// group is a command set up to run in a process group of its own.
type group struct {
	cmd  *exec.Cmd
	lent loan
}

// newGroup sets cmd up to start in a process group of its own, as the
// terminal's foreground job when terminal can be lent. When the command's
// context ends before the command does, the whole group gets SIGTERM, and
// cmd.WaitDelay later the wait for it ends; end then kills what is left.
func newGroup(cmd *exec.Cmd, terminal *Terminal) (*group, error) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	cmd.Cancel = func() error {
		// SIGCONT lets a stopped process act on the SIGTERM.
		err := signalGroup(cmd.Process.Pid, syscall.SIGTERM, syscall.SIGCONT)
		return err
	}
	lent, err := terminal.lend(cmd)
	if err != nil {
		return nil, err
	}
	job := &group{cmd: cmd, lent: lent}
	return job, nil
}

// end cleans up after the command has run: it takes the terminal back, and
// when ctx ended it kills what is left of the group. What a command that
// exits on its own leaves running is left alone, and so is a process of
// another user, such as sudo, which only that user can signal.
func (g *group) end(ctx context.Context) error {
	backErr := g.lent.takeBack()
	ended := ctx.Err() != nil
	started := g.cmd.Process != nil
	if !ended || !started {
		return backErr
	}
	killErr := signalGroup(g.cmd.Process.Pid, syscall.SIGKILL)
	if errors.Is(killErr, os.ErrProcessDone) {
		return backErr
	}
	if killErr != nil {
		killErr = fmt.Errorf("ending what it left running: %w", killErr)
	}
	err := errors.Join(backErr, killErr)
	return err
}

// interrupted reports whether runErr is the exit of a command the owner
// interrupted from the keyboard. Only a command that holds the terminal gets
// the keyboard's signals: it died of SIGINT or SIGQUIT, or exited with the
// status of a shell that traps one of them.
func (g *group) interrupted(runErr error) bool {
	if g.lent.terminal == nil {
		return false
	}
	var exit *exec.ExitError
	if !errors.As(runErr, &exit) {
		return false
	}
	status, ok := exit.Sys().(syscall.WaitStatus)
	if !ok {
		return false
	}
	if status.Signaled() {
		sig := status.Signal()
		byKey := sig == syscall.SIGINT || sig == syscall.SIGQUIT
		return byKey
	}
	code := status.ExitStatus()
	trapped := code == 128+int(syscall.SIGINT) || code == 128+int(syscall.SIGQUIT)
	return trapped
}

// signalGroup sends each signal to the process group that pid leads, and
// returns os.ErrProcessDone when nothing is left of it.
func signalGroup(pid int, signals ...syscall.Signal) error {
	for _, sig := range signals {
		err := syscall.Kill(-pid, sig)
		if errors.Is(err, syscall.ESRCH) {
			return os.ErrProcessDone
		}
		if err != nil {
			name := unix.SignalName(sig)
			err = fmt.Errorf("sending %s to process group %d: %w", name, pid, err)
			return err
		}
	}
	return nil
}
