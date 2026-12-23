package inventory

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// tree writes files, a content per slash-separated path, under dir.
func tree(t *testing.T, dir string, files map[string]string) {
	t.Helper()
	for rel, content := range files {
		path := filepath.Join(dir, filepath.FromSlash(rel))
		require.NoError(t, os.MkdirAll(filepath.Dir(path), 0o755))
		require.NoError(t, os.WriteFile(path, []byte(content), 0o644))
	}
}

func git(t *testing.T, dir string, args ...string) {
	t.Helper()
	cmd := exec.CommandContext(t.Context(), "git", append([]string{"-C", dir}, args...)...)
	// Neither the user's nor the system's configuration: an excludes file
	// there would decide what counts as ignored.
	cmd.Env = append(os.Environ(), "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_NOSYSTEM=1")
	out, err := cmd.CombinedOutput()
	require.NoError(t, err, string(out))
}

func TestACheckoutListsWhatGitTracks(t *testing.T) {
	dir := t.TempDir()
	tree(t, dir, map[string]string{
		".gitignore":                  "*.log\n",
		"features/a/home/conf/one":    "1",
		"features/a/home/conf/sub/z":  "z",
		"features/a/home/conf.d/two":  "2",
		"features/a/home/conf/gone":   "gone",
		"features/a/home/conf/staged": "staged",
	})
	git(t, dir, "init", "-q")
	git(t, dir, "add", ".")
	// Written after the add: one git ignores, one it does not, and one
	// tracked file deleted without telling git.
	tree(t, dir, map[string]string{
		"features/a/home/conf/debug.log": "noise",
		"features/a/home/conf/scratch":   "draft",
	})
	require.NoError(t, os.Remove(filepath.Join(dir, "features/a/home/conf/gone")))

	files, err := Read(t.Context(), dir, time.Minute)
	require.NoError(t, err)

	tracked, untracked := files.Under("features/a/home/conf")
	assert.Equal(t, []string{"features/a/home/conf/one", "features/a/home/conf/staged", "features/a/home/conf/sub/z"}, tracked,
		"not conf.d, whose name only starts the same, nor the deleted or ignored file")
	assert.Equal(t, []string{"features/a/home/conf/scratch"}, untracked)

	one, none := files.Under(filepath.Join("features", "a", "home", "conf", "one"))
	assert.Equal(t, []string{"features/a/home/conf/one"}, one, "a file is itself")
	assert.Empty(t, none)

	absent, _ := files.Under("features/a/home/nothing")
	assert.Empty(t, absent)

	assert.True(t, files.Tracked(filepath.Join("features", "a", "home", "conf.d", "two")))
	assert.False(t, files.Tracked("features/a/home/conf/scratch"))
	assert.False(t, files.Tracked("features/a/home/conf/gone"))
	assert.False(t, files.Tracked("features/a/home/conf"), "a directory is not a file")
}

func TestADirectoryThatIsNoCheckoutListsEveryFile(t *testing.T) {
	dir := t.TempDir()
	tree(t, dir, map[string]string{
		"features/a/home/conf/one":       "1",
		"features/a/home/conf/debug.log": "exported with its commit",
	})
	// An overlay may be reached through a link, as sync's preflight links them.
	link := filepath.Join(t.TempDir(), "overlay")
	require.NoError(t, os.Symlink(dir, link))
	for _, root := range []string{dir, link} {
		files, err := Read(t.Context(), root, time.Minute)
		require.NoError(t, err)
		tracked, untracked := files.Under("features/a/home/conf")
		assert.Equal(t, []string{"features/a/home/conf/debug.log", "features/a/home/conf/one"}, tracked)
		assert.Empty(t, untracked)
	}
}
