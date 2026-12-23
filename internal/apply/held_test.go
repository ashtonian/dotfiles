package apply

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

const appToken = "[settings]\n\"app.token\" = \"secret\"\n"

// withHeldPair gives the machine an "app" feature that needs the app.token
// setting and a "plugin" feature that requires it. app installs a managed
// copy, a zshrc fragment, a package and a stub, and has a teardown hook that
// records its runs in $HOME/.tool-runs; plugin installs a link.
func (m *machine) withHeldPair() {
	m.write("features/app/feature.toml", `id = "app"
default = true
[provides]
copy = [".config/app/app.conf"]
zshrc = "zshrc.zsh"
brew = ["app-cli"]
stub = [{ path = ".apprc", line = "load app" }]
[settings."app.token"]
type = "string"
required = true
env = "APP_TOKEN"
[hooks]
teardown = "teardown.sh"
`)
	m.write("features/app/home/.config/app/app.conf", "v1\n")
	m.write("features/app/zshrc.zsh", "alias app=app-cli\n")
	m.script("features/app/teardown.sh", "echo run >> \"$HOME/.tool-runs\"\n")
	m.write("features/plugin/feature.toml", `id = "plugin"
default = true
requires = ["app"]
[provides]
link = [".config/app/plugin.conf"]
`)
	m.write("features/plugin/home/.config/app/plugin.conf", "plugin\n")
}

func (m *machine) generatedFile(name string) string {
	m.t.Helper()
	data, err := os.ReadFile(filepath.Join(m.generated, name))
	require.NoError(m.t, err)
	text := string(data)
	return text
}

func TestAHeldFeatureKeepsWhatItInstalled(t *testing.T) {
	m := newMachine(t)
	m.withHeldPair()
	m.machineTOML = appToken
	first := m.run(false)
	require.Empty(t, first.Problems)
	conf, link, stub := m.at(".config/app/app.conf"), m.at(".config/app/plugin.conf"), m.at(".apprc")
	require.FileExists(t, conf)
	require.FileExists(t, link)
	require.FileExists(t, stub)
	installed := *m.state

	// The setting loses its value, and the repository moves on meanwhile.
	m.machineTOML = "profiles = []\n"
	m.write("features/app/home/.config/app/app.conf", "v2\n")
	held := m.plan().Held
	require.Equal(t, map[string]string{
		"app":    "until these settings have values: app.token",
		"plugin": "until app, which it requires, can run",
	}, held)

	// The setting's export leaves env.sh with its value; nothing else changes.
	exportGone := map[string]int{"write": 1}
	dry := m.run(true)
	assert.Equal(t, exportGone, kinds(dry))
	report := m.run(false)
	assert.Equal(t, exportGone, kinds(report), "nothing is installed, updated or removed")
	assert.Empty(t, report.Problems)
	assert.NotContains(t, m.generatedFile("env.sh"), "APP_TOKEN")
	assert.Empty(t, m.run(false).Actions)
	content, err := os.ReadFile(conf)
	require.NoError(t, err)
	assert.Equal(t, "v1\n", string(content), "the copy stays as it was installed")
	assert.FileExists(t, link, "what requires the held feature stays too")
	assert.FileExists(t, stub)
	assert.Contains(t, m.generatedFile("zshrc.zsh"), "alias app=app-cli")
	assert.Contains(t, m.generatedFile("Brewfile"), `brew "app-cli" # app`)
	assert.Zero(t, m.runs(".tool-runs"), "a held feature is not torn down")
	assert.Equal(t, installed.Copies, m.state.Copies)
	assert.Equal(t, installed.Links, m.state.Links)
	assert.Equal(t, installed.Stubs, m.state.Stubs)
	assert.Equal(t, installed.Teardowns, m.state.Teardowns)
	assert.Equal(t, installed.Features, m.state.Features)

	// Features that can run still converge beside it.
	m.write("features/shell/home/.config/shell/c.sh", "c\n")
	beside := m.run(false)
	assert.Equal(t, map[string]int{"link": 1}, kinds(beside))

	// With its value back, the feature converges again.
	m.machineTOML = appToken
	resumed := m.run(false)
	assert.Empty(t, resumed.Problems)
	assert.Equal(t, map[string]int{"update-copy": 1, "write": 1}, kinds(resumed), "the copy, and env.sh for the setting's export")
	content, err = os.ReadFile(conf)
	require.NoError(t, err)
	assert.Equal(t, "v2\n", string(content))

	// Turning it off is still what removes it.
	m.machineTOML = ""
	m.disable = []string{"app", "plugin"}
	off := m.run(false)
	assert.Empty(t, off.Problems)
	assert.NoFileExists(t, conf)
	assert.NoFileExists(t, link)
	assert.Equal(t, 1, m.runs(".tool-runs"), "the teardown hook runs once the feature is off")
	assert.NotContains(t, m.generatedFile("zshrc.zsh"), "alias app")
	assert.NotContains(t, m.state.Features, "app")
	assert.NotContains(t, m.state.Features, "plugin")
}

func TestAHeldFeatureThatWasNeverInstalledGetsNothing(t *testing.T) {
	m := newMachine(t)
	m.withHeldPair()
	for range 2 {
		report := m.run(false)
		assert.Empty(t, report.Problems)
		assert.NoFileExists(t, m.at(".config/app/app.conf"))
		assert.NoFileExists(t, m.at(".config/app/plugin.conf"))
		assert.NoFileExists(t, m.at(".apprc"))
		assert.NotContains(t, m.generatedFile("zshrc.zsh"), "alias app")
		assert.NotContains(t, m.generatedFile("Brewfile"), "app-cli")
		assert.Empty(t, m.state.Teardowns)
		assert.Equal(t, map[string]bool{"shell": true, "prefs": true}, m.state.Features)
	}

	m.machineTOML = appToken
	report := m.run(false)
	assert.Empty(t, report.Problems)
	assert.FileExists(t, m.at(".config/app/app.conf"))
	assert.Contains(t, m.generatedFile("zshrc.zsh"), "alias app=app-cli")
	assert.Contains(t, m.state.Features, "app")
}
