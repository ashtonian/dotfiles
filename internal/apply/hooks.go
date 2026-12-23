package apply

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"slices"
	"strings"
	"time"

	"github.com/ashtonian/dotfiles/internal/plan"
)

// checkOutputLimit bounds what apply reads of a check's standard output; the
// one JSON object a check prints is far smaller.
const checkOutputLimit = 64 << 10

// DefaultHookGrace is Env.HookGrace when that is zero.
const DefaultHookGrace = 5 * time.Second

// ErrNoTerminal means the process has no terminal to lend to a hook.
var ErrNoTerminal = errors.New("no controlling terminal")

// errInterrupted means the owner interrupted a hook that held the terminal,
// which ends the run as interrupting apply itself does.
var errInterrupted = errors.New("interrupted at the terminal")

// checkStates are the states a check reports; see manifest.Check.
func checkStates() []string {
	states := []string{"ok", "pending", "drift", "missing", "error"}
	return states
}

type checkResult struct {
	State  string `json:"state"`
	Detail string `json:"detail"`
}

func (c checkResult) String() string {
	if c.Detail == "" {
		return c.State
	}
	text := c.State + ": " + c.Detail
	return text
}

// hook records h's teardown hook and runs its check, unless its feature is
// held. While the check reports
// anything but ok or pending, the apply hook runs and the check runs again to
// confirm it; a sudo hook outside `apply --sudo` is reported instead. Pending,
// before or after the hook, waits for the event its detail names, such as a
// restart. A hook or check that fails is a problem for the owner, never the
// end of the run; one the owner interrupts ends it.
func (r *runner) hook(ctx context.Context, h plan.Hook) error {
	if r.held(h.Feature) {
		// Its hooks wait with it; the teardown it recorded is the one that
		// undoes what is installed.
		carry(r.next.Teardowns, r.prev.Teardowns, h.Feature)
		return nil
	}
	if h.Teardown != "" {
		script, err := os.ReadFile(h.Teardown)
		if err != nil {
			err = fmt.Errorf("apply: reading %s's teardown hook: %w", h.Feature, err)
			return err
		}
		r.next.Teardowns[h.Feature] = TeardownRecord{Script: script, Sudo: h.Sudo,
			TimeoutSeconds: int64(h.Timeout / time.Second), Env: h.Env}
	}
	if h.Check == "" {
		return nil
	}
	before, err := r.check(ctx, h)
	if err != nil {
		err = r.hookFailed(ctx, h.Feature, err)
		return err
	}
	switch before.State {
	case "ok":
		return nil
	case "pending":
		r.wait(h.Feature, before.Detail)
		return nil
	}
	switch {
	case h.Apply == "":
		r.problem(h.Feature, before.String())
	case h.Sudo && !r.env.Sudo:
		r.problem(h.Feature, before.String()+"; run `dotfiles apply --sudo`")
	case r.dryRun:
		r.act("hook", h.Feature, before.String())
	default:
		runScriptErr := r.runScript(ctx, h.Feature, "hooks.apply", h.Apply, h.Env, h.Timeout, h.Sudo, nil)
		if runScriptErr != nil {
			err = r.hookFailed(ctx, h.Feature, runScriptErr)
			return err
		}
		after, err := r.check(ctx, h)
		if err != nil {
			err = r.hookFailed(ctx, h.Feature, err)
			return err
		}
		switch after.State {
		case "ok":
		case "pending":
			r.wait(h.Feature, after.Detail)
		default:
			r.problem(h.Feature, "hooks.apply ran, and the check still reports "+after.String())
			return nil
		}
		r.act("hook", h.Feature, before.String())
	}
	return nil
}

// teardownHooks runs the recorded teardown of each feature that is no longer
// enabled. A teardown that fails, or that needs `apply --sudo`, keeps its
// record, so a later run tries again.
func (r *runner) teardownHooks(ctx context.Context) error {
	p := r.plan
	for _, id := range sortedKeys(r.prev.Teardowns) {
		if slices.Contains(p.Enabled, id) {
			continue // hook recorded its current teardown, if it still has one
		}
		rec := r.prev.Teardowns[id]
		switch {
		case rec.Sudo && !r.env.Sudo:
			r.next.Teardowns[id] = rec
			r.problem(id, "turned off, and its teardown needs administrator rights; run `dotfiles apply --sudo`")
		case r.dryRun:
			r.act("teardown", id, "hooks.teardown")
		default:
			err := r.runTeardown(ctx, id, rec)
			if err != nil {
				stopErr := stopped(ctx, id, err)
				if stopErr != nil {
					return stopErr
				}
				r.next.Teardowns[id] = rec
				r.problem(id, fmt.Sprintf("turned off, and %v; the next apply runs it again", err))
				continue
			}
			r.act("teardown", id, "hooks.teardown")
		}
	}
	return nil
}

// hookFailed reports err as a problem of feature, unless it means the run
// itself was stopped, which ends it.
func (r *runner) hookFailed(ctx context.Context, feature string, err error) error {
	stopErr := stopped(ctx, feature, err)
	if stopErr != nil {
		return stopErr
	}
	r.problem(feature, err.Error())
	return nil
}

// stopped returns the error that ends the run when err, the failure of one
// of feature's scripts, came from stopping the run: the run was cancelled, or
// the owner interrupted a hook that held the terminal.
func stopped(ctx context.Context, feature string, err error) error {
	if errors.Is(err, errInterrupted) {
		err = fmt.Errorf("%s: %w", feature, err)
		return err
	}
	ctxErr := ctx.Err()
	return ctxErr
}

// check runs h's check script and decodes the state it reports.
func (r *runner) check(ctx context.Context, h plan.Hook) (checkResult, error) {
	out := &cappedBuffer{limit: checkOutputLimit}
	err := r.runScript(ctx, h.Feature, "check.script", h.Check, h.Env, h.CheckTimeout, false, out)
	if err != nil {
		return checkResult{}, err
	}
	if out.overflow {
		err = fmt.Errorf("check.script printed more than %d bytes", checkOutputLimit)
		return checkResult{}, err
	}
	dec := json.NewDecoder(bytes.NewReader(out.Bytes()))
	dec.DisallowUnknownFields()
	var res checkResult
	err = dec.Decode(&res)
	if err != nil {
		err = fmt.Errorf("check.script printed %q, not one JSON object with state and detail: %w", out.String(), err)
		return checkResult{}, err
	}
	if dec.More() {
		err = fmt.Errorf("check.script printed more than one JSON object")
		return checkResult{}, err
	}
	states := checkStates()
	if !slices.Contains(states, res.State) {
		err = fmt.Errorf("check.script reported state %q (want one of %s)", res.State, strings.Join(states, ", "))
		return checkResult{}, err
	}
	return res, nil
}

// runTeardown runs rec's script from a private temporary copy: the feature's
// own file may be gone.
func (r *runner) runTeardown(ctx context.Context, feature string, rec TeardownRecord) error {
	f, err := os.CreateTemp("", "dotfiles-teardown-*")
	if err != nil {
		err = fmt.Errorf("hooks.teardown: creating its temporary copy: %w", err)
		return err
	}
	path := f.Name()
	defer func() {
		// The copy sits in the system's temporary directory, which the system
		// clears; a failed removal changes nothing for the run.
		_ = os.Remove(path)
	}()
	_, werr := f.Write(rec.Script)
	cerr := f.Close()
	err = errors.Join(werr, cerr, os.Chmod(path, 0o700))
	if err != nil {
		err = fmt.Errorf("hooks.teardown: writing its temporary copy: %w", err)
		return err
	}
	err = r.runScript(ctx, feature, "hooks.teardown", path, rec.Env, time.Duration(rec.TimeoutSeconds)*time.Second, rec.Sudo, nil)
	return err
}

// runScript runs path in the home directory with the hook environment:
// apply's own, the feature's settings, HOME, DOTFILES_DIR (the repository)
// and DOTFILES_FEATURE. Its output goes to HookOutput, or standard output to
// stdout when given. An interactive script, a sudo hook, reads HookStdin and
// borrows the terminal. The script runs in a process group of its own, which
// is ended with it when it runs out of time or the run is cancelled.
func (r *runner) runScript(ctx context.Context, feature, key, path string, env []string, timeout time.Duration, interactive bool, stdout io.Writer) error {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, path)
	cmd.Dir = r.env.Home
	// Later entries win: the feature's settings over apply's environment.
	cmd.Env = append(os.Environ(), env...)
	cmd.Env = append(cmd.Env, "HOME="+r.env.Home, "DOTFILES_DIR="+r.env.Roots[0].Dir, "DOTFILES_FEATURE="+feature)
	output := r.env.HookOutput
	if output == nil {
		output = io.Discard
	}
	cmd.Stdout, cmd.Stderr = output, output
	if stdout != nil {
		cmd.Stdout = stdout
	}
	var terminal *Terminal
	if interactive {
		cmd.Stdin = r.env.HookStdin
		terminal = r.env.Terminal
	}
	grace := r.env.HookGrace
	if grace == 0 {
		grace = DefaultHookGrace
	}
	// Bounds the wait after the script is told to stop, and the wait for its
	// output to close when something it started holds that open.
	cmd.WaitDelay = grace
	job, err := newGroup(cmd, terminal)
	if err != nil {
		err = fmt.Errorf("%s: %w", key, err)
		return err
	}
	runErr := cmd.Run()
	endErr := job.end(ctx)
	if endErr != nil {
		endErr = fmt.Errorf("%s: %w", key, endErr)
	}
	var exit *exec.ExitError
	switch {
	case runErr == nil:
		return endErr
	case job.interrupted(runErr):
		err = fmt.Errorf("%s: %w", key, errInterrupted)
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		err = fmt.Errorf("%s did not finish within %s", key, timeout)
	case errors.Is(runErr, exec.ErrWaitDelay):
		err = fmt.Errorf("%s exited, and something it started kept its output open for %s more", key, grace)
	case errors.As(runErr, &exit) && exit.Exited():
		err = fmt.Errorf("%s exited with status %d", key, exit.ExitCode())
	case errors.As(runErr, &exit):
		err = fmt.Errorf("%s did not exit on its own: %s", key, exit.ProcessState)
	default:
		err = fmt.Errorf("%s: %w", key, runErr)
	}
	err = errors.Join(err, endErr)
	return err
}

// cappedBuffer keeps the first limit bytes written to it and notes whether
// more came.
type cappedBuffer struct {
	bytes.Buffer
	limit    int
	overflow bool
}

func (b *cappedBuffer) Write(p []byte) (int, error) {
	room := b.limit - b.Len()
	if len(p) > room {
		b.overflow = true
		b.Buffer.Write(p[:max(room, 0)])
		// The rest is dropped, and counted as written so the writer goes on.
		accepted := len(p)
		return accepted, nil
	}
	written, err := b.Buffer.Write(p)
	return written, err
}
