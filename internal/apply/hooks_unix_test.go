//go:build unix

package apply

import (
	"errors"
	"os"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// pid reads the process id a hook wrote to a file in the home.
func (m *machine) pid(name string) int {
	m.t.Helper()
	data, err := os.ReadFile(m.at(name))
	require.NoError(m.t, err)
	pid, err := strconv.Atoi(strings.TrimSpace(string(data)))
	require.NoError(m.t, err)
	return pid
}

// gone reports whether nothing is left of what signal 0 addresses: a
// process, or with a negative id every process of a group.
func gone(id int) bool {
	err := syscall.Kill(id, 0)
	none := errors.Is(err, syscall.ESRCH)
	return none
}

func TestAHookThatRunsOutOfTimeIsEndedWithEverythingItStarted(t *testing.T) {
	m := newMachine(t)
	m.grace = 300 * time.Millisecond
	m.withConvergingHook("timeout = \"500ms\"\n")
	// The hook leads its process group, so its id is the group's. One child
	// ends on SIGTERM as the hook does; the other ignores it.
	m.script("features/tool/apply.sh", `echo $$ > "$HOME/.tool-group"
trap 'echo trapped > "$HOME/.tool-trapped"; exit 0' TERM
sleep 300 &
(trap '' TERM; sleep 300) &
echo $! > "$HOME/.tool-stubborn"
wait
`)
	report := m.run(false)
	assert.Equal(t, []string{"hooks.apply did not finish within 500ms"}, problemsOf(report, "tool"))
	assert.FileExists(t, m.at(".tool-trapped"), "the hook got SIGTERM, and time to act on it")
	assert.NoFileExists(t, m.at(".tool-ok"))
	group, stubborn := m.pid(".tool-group"), m.pid(".tool-stubborn")
	// A killed process exists until its parent, by now init, has collected it.
	assert.Eventually(t, func() bool {
		none := gone(-group) && gone(stubborn)
		return none
	}, 10*time.Second, 20*time.Millisecond, "nothing the hook started outlives it")
}

func TestWhatAHookLeavesRunningWhenItExitsIsLeftAlone(t *testing.T) {
	m := newMachine(t)
	m.grace = 300 * time.Millisecond
	m.withConvergingHook("")
	m.script("features/tool/apply.sh", `sleep 300 > /dev/null 2>&1 &
echo $! > "$HOME/.tool-service"
touch "$HOME/.tool-ok"
`)
	report := m.run(false)
	service := m.pid(".tool-service")
	t.Cleanup(func() {
		// The test's own leftover; it may be gone already.
		_ = syscall.Kill(service, syscall.SIGKILL)
	})
	assert.Empty(t, report.Problems)
	assert.Equal(t, 1, kinds(report)["hook"])
	assert.False(t, gone(service), "a hook may start something that outlives it")
}

func TestAHookWhoseChildKeepsItsOutputOpenIsAProblem(t *testing.T) {
	m := newMachine(t)
	m.grace = 300 * time.Millisecond
	m.withConvergingHook("")
	m.script("features/tool/apply.sh", `sleep 300 &
echo $! > "$HOME/.tool-service"
touch "$HOME/.tool-ok"
`)
	report := m.run(false)
	service := m.pid(".tool-service")
	t.Cleanup(func() {
		_ = syscall.Kill(service, syscall.SIGKILL)
	})
	assert.Equal(t, []string{"hooks.apply exited, and something it started kept its output open for 300ms more"}, problemsOf(report, "tool"))
	assert.False(t, gone(service), "the hook exited on its own, so what it started stays")
}

func TestAScriptEndedByASignalSaysSo(t *testing.T) {
	m := newMachine(t)
	m.withConvergingHook("")
	m.script("features/tool/apply.sh", "kill -KILL $$\n")
	report := m.run(false)
	assert.Equal(t, []string{"hooks.apply did not exit on its own: signal: killed"}, problemsOf(report, "tool"))
}
