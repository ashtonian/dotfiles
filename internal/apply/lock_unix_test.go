//go:build !windows

package apply

import (
	"context"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestLockWaitsForTheRunThatHoldsIt(t *testing.T) {
	path := filepath.Join(t.TempDir(), "state", "apply.lock")
	unexpected := func() { t.Error("the lock was free, so nothing waits") }
	release, err := Lock(t.Context(), path, unexpected)
	require.NoError(t, err)

	told := make(chan struct{}, 2)
	waiting := func() { told <- struct{}{} }
	type result struct {
		unlock func() error
		err    error
	}
	acquired := make(chan result, 1)
	go func() {
		unlock, lockErr := Lock(t.Context(), path, waiting)
		acquired <- result{unlock, lockErr}
	}()

	<-told
	select {
	case got := <-acquired:
		t.Fatalf("the second run did not wait: %v", got.err)
	default:
	}
	require.NoError(t, release())
	got := <-acquired
	require.NoError(t, got.err)
	require.NoError(t, got.unlock())
	assert.Empty(t, told, "a waiting run says so once")
}

func TestLockGivesUpWhenItsContextEnds(t *testing.T) {
	path := filepath.Join(t.TempDir(), "apply.lock")
	release, err := Lock(t.Context(), path, func() {})
	require.NoError(t, err)

	// The waiter is told before it looks at its context, so ending the
	// context there makes its first wait the last.
	ctx, cancel := context.WithCancel(t.Context())
	_, err = Lock(ctx, path, cancel)
	require.ErrorIs(t, err, context.Canceled)
	require.ErrorContains(t, err, "another dotfiles run holds "+path)

	require.NoError(t, release())
	again, err := Lock(t.Context(), path, func() {})
	require.NoError(t, err, "a run that gave up holds nothing")
	require.NoError(t, again())
}
