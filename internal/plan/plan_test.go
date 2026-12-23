package plan

import (
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/ashtonian/dotfiles/internal/inventory"
	"github.com/ashtonian/dotfiles/internal/launchd"
	"github.com/ashtonian/dotfiles/internal/manifest"
	"github.com/ashtonian/dotfiles/internal/resolve"
)

// feature writes files under a throwaway features/<id>/ directory and returns
// the feature with its Dir set, as manifest.LoadFeatures would.
func feature(t *testing.T, root string, f manifest.Feature, files map[string]string) *manifest.Feature {
	t.Helper()
	f.Dir = filepath.Join(root, "features", f.ID)
	for rel, content := range files {
		path := filepath.Join(f.Dir, rel)
		require.NoError(t, os.MkdirAll(filepath.Dir(path), 0o755))
		require.NoError(t, os.WriteFile(path, []byte(content), 0o644))
	}
	require.NoError(t, os.MkdirAll(f.Dir, 0o755))
	feature := &f
	return feature
}

// walked is root as the one root of a plan, offering the files git tracks in
// it, or every file when it is no checkout.
func walked(t *testing.T, root string) []Root {
	t.Helper()
	files, err := inventory.Read(t.Context(), root, time.Minute)
	require.NoError(t, err)
	roots := []Root{{Dir: root, Files: files}}
	return roots
}

func generated(t *testing.T, p *Plan, name string) string {
	t.Helper()
	for _, f := range p.Generated {
		base := filepath.Base(f.Path)
		if base == name {
			content := string(f.Content)
			return content
		}
	}
	t.Fatalf("no generated %s", name)
	return ""
}

func TestBrewfileFollowsThePlatform(t *testing.T) {
	root := t.TempDir()
	pkgs := feature(t, root, manifest.Feature{ID: "pkgs", Provides: manifest.Provides{
		Tap:  []string{"owner/tap"},
		Brew: []string{"git", "zoxide", "owner/tap/tool", "owner/tap/linked"}, BrewLink: map[string]bool{"zoxide": false, "owner/tap/linked": false},
		Cask: []string{"iterm2", "owner/tap/app"}, Mas: []manifest.MasApp{{Name: "Things", ID: 904280696}},
		Flatpak: []string{"org.example.App"}, Vscode: []string{"golang.go"}, Go: []string{"golang.org/x/tools/gopls@latest"},
	}}, nil)
	again := feature(t, root, manifest.Feature{ID: "again", Provides: manifest.Provides{Brew: []string{"git"}}}, nil)
	features := map[string]*manifest.Feature{"pkgs": pkgs, "again": again}

	tests := []struct {
		goos          string
		want, without []string
	}{
		{"darwin", []string{`cask "iterm2" # pkgs`, `cask "owner/tap/app", trusted: true # pkgs`,
			`mas "Things", id: 904280696 # pkgs`}, []string{"flatpak"}},
		{"linux", []string{`flatpak "org.example.App" # pkgs`}, []string{"cask ", "mas "}},
	}
	for _, tt := range tests {
		t.Run(tt.goos, func(t *testing.T) {
			p, err := Build(features, Selection{Enabled: []string{"pkgs", "again"}}, nil, nil, Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: tt.goos})
			require.NoError(t, err)
			brewfile := generated(t, p, "Brewfile")
			for _, line := range append([]string{`tap "owner/tap" # pkgs`, `brew "git" # pkgs`, `brew "zoxide", link: false # pkgs`,
				`brew "owner/tap/tool", trusted: true # pkgs`, `brew "owner/tap/linked", link: false, trusted: true # pkgs`,
				`vscode "golang.go" # pkgs`, `go "golang.org/x/tools/gopls@latest" # pkgs`}, tt.want...) {
				assert.Contains(t, brewfile, line+"\n")
			}
			assert.NotContains(t, brewfile, `tap "owner/tap", trusted`, "trust covers the named items, never the whole tap")
			for _, absent := range tt.without {
				assert.NotContains(t, brewfile, absent)
			}
			assert.Equal(t, 1, strings.Count(brewfile, `brew "git"`), "a package two features list is installed once")
		})
	}
}

func TestTwoFeaturesCannotInstallOneFile(t *testing.T) {
	root := t.TempDir()
	files := map[string]string{"home/.config/tool/config": "x\n"}
	a := feature(t, root, manifest.Feature{ID: "a", Provides: manifest.Provides{Link: []string{".config/tool"}}}, files)
	b := feature(t, root, manifest.Feature{ID: "b", Provides: manifest.Provides{Copy: []string{".config/tool/config"}}}, files)
	_, err := Build(map[string]*manifest.Feature{"a": a, "b": b}, Selection{Enabled: []string{"a", "b"}}, nil, nil,
		Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: "linux"})
	require.ErrorIs(t, err, ErrPlan)
	assert.Contains(t, err.Error(), "a and b both install")
}

func TestPrefsArePlannedPerKey(t *testing.T) {
	root := t.TempDir()
	env := Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: "darwin"}
	theme := feature(t, root, manifest.Feature{ID: "theme", Provides: manifest.Provides{Prefs: map[string]string{
		"muxy": "muxy.toml", "claude": "claude.toml"}}}, map[string]string{
		"muxy.toml":   "\"appearance.dark_theme\" = \"Dracula\"\n",
		"claude.toml": "theme = \"custom:dracula\"\n",
	})
	p, err := Build(map[string]*manifest.Feature{"theme": theme}, Selection{Enabled: []string{"theme"}}, nil, nil, env)
	require.NoError(t, err)
	assert.Equal(t, []Pref{
		{Store: "claude", Key: "theme", Value: "custom:dracula", Shared: "custom:dracula", Feature: "theme", File: filepath.Join(theme.Dir, "claude.toml")},
		{Store: "muxy", Key: "appearance.dark_theme", Value: "Dracula", Shared: "Dracula", Feature: "theme", File: filepath.Join(theme.Dir, "muxy.toml")},
	}, p.Prefs)
	assert.Equal(t, "theme", p.Prefs[0].SetBy())

	tests := []struct {
		name  string
		files map[string]string // the second feature's prefs files
		want  string
	}{
		{"two features owning one key", map[string]string{"muxy.toml": "\"appearance.dark_theme\" = \"Nord\"\n"},
			"theme and other both install muxy:appearance.dark_theme"},
		{"a whole Muxy section", map[string]string{"muxy.toml": "appearance = { dark_theme = \"Nord\" }\n"},
			"muxy: appearance is a table"},
		{"a line adopt could not rewrite", map[string]string{"muxy.toml": "[appearance]\n"}, "a table header"},
		{"a missing file", map[string]string{}, "no such file"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			other := feature(t, t.TempDir(), manifest.Feature{ID: "other", Provides: manifest.Provides{Prefs: map[string]string{"muxy": "muxy.toml"}}}, tt.files)
			_, err := Build(map[string]*manifest.Feature{"theme": theme, "other": other}, Selection{Enabled: []string{"theme", "other"}}, nil, nil, env)
			require.ErrorIs(t, err, ErrPlan)
			assert.Contains(t, err.Error(), tt.want)
		})
	}
}

func TestPrefOverridesFollowTheSettingsOrder(t *testing.T) {
	root := t.TempDir()
	env := Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GOOS: "darwin"}
	term := feature(t, root, manifest.Feature{ID: "term", Provides: manifest.Provides{Prefs: map[string]string{"muxy": "muxy.toml"}}},
		map[string]string{"muxy.toml": "\"terminal.font_size\" = 14.0\n\"appearance.dark_theme\" = \"Dracula\"\n\"appearance.tips_visible\" = false\n"})
	off := feature(t, t.TempDir(), manifest.Feature{ID: "off", Provides: manifest.Provides{Prefs: map[string]string{"claude": "claude.toml"}}},
		map[string]string{"claude.toml": "theme = \"dark\"\n"})
	features := map[string]*manifest.Feature{"term": term, "off": off}
	layers := []resolve.PrefLayer{
		{Source: "profile:laptop", File: "/repo/profiles/laptop.toml", Values: map[string]any{
			"muxy:terminal.font_size": 13.0, "muxy:appearance.dark_theme": "Nord", "claude:theme": "light"}},
		{Source: "machine", File: "/home/.config/dotfiles/machine.toml", Values: map[string]any{"muxy:terminal.font_size": int64(12)}},
	}
	p, err := Build(features, Selection{Enabled: []string{"term"}}, nil, layers, env)
	require.NoError(t, err)
	byID := map[string]Pref{}
	for _, pr := range p.Prefs {
		byID[pr.ID()] = pr
	}
	assert.Equal(t, Pref{Store: "muxy", Key: "terminal.font_size", Value: int64(12), Shared: 14.0, Feature: "term",
		Origin: "machine", File: "/home/.config/dotfiles/machine.toml"}, byID["muxy:terminal.font_size"], "machine.toml wins")
	assert.Equal(t, "profile:laptop", byID["muxy:appearance.dark_theme"].SetBy(), "then the profile")
	assert.Equal(t, "Nord", byID["muxy:appearance.dark_theme"].Value)
	assert.Equal(t, "term", byID["muxy:appearance.tips_visible"].SetBy(), "then the feature")
	assert.Len(t, p.Prefs, 3, "a profile's override for a feature that is off here plans nothing")
	assert.Empty(t, p.IgnoredPrefs, "and is not reported: profiles are shared")

	machineOff := resolve.PrefLayer{Source: "machine", File: "machine.toml", Values: map[string]any{"claude:theme": "light"}}
	p, err = Build(features, Selection{Enabled: []string{"term"}}, nil, []resolve.PrefLayer{machineOff}, env)
	require.NoError(t, err, "machine.toml naming a setting a feature that is off owns is no error")
	assert.Len(t, p.Prefs, 3)
	assert.Equal(t, []IgnoredPref{{ID: "claude:theme", Feature: "off", File: "machine.toml"}}, p.IgnoredPrefs,
		"it is reported as ignored")

	tests := []struct {
		name  string
		layer resolve.PrefLayer
		want  string
	}{
		{"machine.toml naming a setting no feature owns", resolve.PrefLayer{Source: "machine", File: "machine.toml",
			Values: map[string]any{"muxy:terminal.font_siz": 13.0}}, `machine.toml: [prefs] "muxy:terminal.font_siz": no feature owns this setting`},
		{"a profile naming a setting no feature owns", resolve.PrefLayer{Source: "profile:laptop", File: "laptop.toml",
			Values: map[string]any{"muxy:terminal.font_siz": 13.0}}, `laptop.toml: [prefs] "muxy:terminal.font_siz": no feature owns this setting`},
		{"no store", resolve.PrefLayer{Source: "machine", File: "machine.toml",
			Values: map[string]any{"terminal.font_size": 13.0}}, `does not name an app setting`},
		{"a whole Muxy section", resolve.PrefLayer{Source: "machine", File: "machine.toml",
			Values: map[string]any{"muxy:terminal": map[string]any{"font_size": 13.0}}}, "muxy: terminal is a table"},
		{"a date", resolve.PrefLayer{Source: "machine", File: "machine.toml",
			Values: map[string]any{"muxy:terminal.font_size": time.Date(2026, 11, 20, 0, 0, 0, 0, time.UTC)}}, "is not a setting value"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := Build(features, Selection{Enabled: []string{"term"}}, nil, []resolve.PrefLayer{tt.layer}, env)
			require.ErrorIs(t, err, ErrPlan)
			assert.Contains(t, err.Error(), tt.want)
		})
	}
}

func TestRetireSkipsPathsAFeatureInstalls(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	now := feature(t, root, manifest.Feature{ID: "now", Provides: manifest.Provides{Link: []string{".toolrc"}}},
		map[string]string{"home/.toolrc": "x\n"})
	old := feature(t, root, manifest.Feature{ID: "old", Retire: []string{".toolrc", ".gone"}}, nil)
	p, err := Build(map[string]*manifest.Feature{"now": now, "old": old}, Selection{Enabled: []string{"now"}}, nil, nil,
		Env{Roots: walked(t, root), Home: home, GeneratedDir: filepath.Join(root, "gen"), GOOS: "linux"})
	require.NoError(t, err)
	assert.Equal(t, []string{filepath.Join(home, ".gone")}, p.Retire,
		"a disabled feature's retired paths are still retired, except one an enabled feature installs")
}

func TestSettingExports(t *testing.T) {
	root := t.TempDir()
	f := feature(t, root, manifest.Feature{ID: "env", Settings: map[string]manifest.Setting{
		"paths.cache": {Type: "path", Env: "TOOL_CACHE"},
		"tool.label":  {Type: "string", Env: "TOOL_LABEL"},
		"tool.jobs":   {Type: "int", Env: "TOOL_JOBS"},
		"tool.quiet":  {Type: "bool"},
	}}, nil)
	values := map[string]any{"paths.cache": "~/Library/Caches/it's", "tool.label": "a'b $HOME", "tool.jobs": int64(4), "tool.quiet": true}
	p, err := Build(map[string]*manifest.Feature{"env": f}, Selection{Enabled: []string{"env"}}, values, nil,
		Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: "darwin"})
	require.NoError(t, err)
	env := generated(t, p, "env.sh")
	assert.Contains(t, env, `[ -n "${TOOL_CACHE:-}" ] || TOOL_CACHE="$HOME"/'Library/Caches/it'\''s'; export TOOL_CACHE # paths.cache`)
	assert.Contains(t, env, `[ -n "${TOOL_LABEL:-}" ] || TOOL_LABEL='a'\''b $HOME'; export TOOL_LABEL # tool.label`)
	assert.Contains(t, env, `[ -n "${TOOL_JOBS:-}" ] || TOOL_JOBS='4'; export TOOL_JOBS # tool.jobs`)
	assert.NotContains(t, env, "tool.quiet", "a setting without an env name is not exported")
}

func TestLinkHoldsAreExpandedForTheHome(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	tool := feature(t, root, manifest.Feature{ID: "tool", Provides: manifest.Provides{
		Link:             []string{".local/bin/tool", ".local/bin/helper"},
		LinkUnlessExists: map[string][]string{".local/bin/tool": {"~/.local/bin/.tool", "/opt/tool"}},
	}}, map[string]string{"home/.local/bin/tool": "", "home/.local/bin/helper": ""})

	p, err := Build(map[string]*manifest.Feature{"tool": tool}, Selection{Enabled: []string{"tool"}}, nil, nil,
		Env{Roots: walked(t, root), Home: home, GeneratedDir: filepath.Join(home, "gen"), GOOS: "darwin"})
	require.NoError(t, err)
	holds := map[string][]string{}
	for _, l := range p.Links {
		holds[filepath.Base(l.Target)] = l.UnlessExists
	}
	assert.Equal(t, map[string][]string{
		"tool":   {filepath.Join(home, ".local/bin/.tool"), "/opt/tool"},
		"helper": nil,
	}, holds)
}

func TestALinkHoldUnderLibraryIsRefused(t *testing.T) {
	root := t.TempDir()
	app := feature(t, root, manifest.Feature{ID: "app", Provides: manifest.Provides{
		Link:             []string{"Library/Preferences/app.plist"},
		LinkUnlessExists: map[string][]string{"Library/Preferences/app.plist": {"~/.app"}},
	}}, map[string]string{"home/Library/Preferences/app.plist": ""})

	for _, goos := range []string{"darwin", "linux"} {
		_, err := Build(map[string]*manifest.Feature{"app": app}, Selection{Enabled: []string{"app"}}, nil, nil,
			Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: goos})
		require.ErrorIs(t, err, ErrPlan, goos)
		assert.Contains(t, err.Error(), "installed as copies on macOS, which it cannot hold")
	}
}

const agentTemplate = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.example.trim</string>
    <key>ProgramArguments</key>
    <array><string>$HOME/.dotfiles/bin/trim</string></array>
    <key>StandardOutPath</key>
    <string>$HOME/Library/Logs/trim/trim.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/trim.err</string>
</dict>
</plist>
`

func TestLaunchAgentsRenderForTheHome(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	trim := feature(t, root, manifest.Feature{ID: "trim", Platforms: []string{"darwin"}, Provides: manifest.Provides{
		LaunchAgent: []manifest.LaunchAgent{{Plist: "launchagents/com.example.trim.plist",
			WhenExists: []string{"/opt/homebrew/bin/go", "~/.config/trim/on"}}},
	}}, map[string]string{"launchagents/com.example.trim.plist": agentTemplate})

	p, err := Build(map[string]*manifest.Feature{"trim": trim}, Selection{Enabled: []string{"trim"}}, nil, nil, Env{Roots: walked(t, root), Home: home, GeneratedDir: filepath.Join(home, "gen"), GOOS: "darwin"})
	require.NoError(t, err)
	require.Len(t, p.LaunchAgents, 1)
	a := p.LaunchAgents[0]
	assert.Equal(t, "com.example.trim", a.Label)
	assert.Equal(t, filepath.Join(home, "Library/LaunchAgents/com.example.trim.plist"), a.Target)
	assert.Equal(t, filepath.Join(trim.Dir, "launchagents/com.example.trim.plist"), a.Source)
	assert.Contains(t, string(a.Content), "<string>"+home+"/.dotfiles/bin/trim</string>")
	assert.NotContains(t, string(a.Content), "$HOME")
	assert.Equal(t, []string{"/opt/homebrew/bin/go", filepath.Join(home, ".config/trim/on")}, a.WhenExists)
	assert.Equal(t, []string{filepath.Join(home, "Library/Logs/trim")}, a.LogDirs, "only log directories under home are created")
	assert.False(t, a.KeepAlive)
	def, err := launchd.Definition(a.Content)
	require.NoError(t, err)
	assert.Equal(t, def, a.Definition)
}

func TestLaunchAgentsOfFeaturesOffHereAreListedForRemoval(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	features := map[string]*manifest.Feature{}
	for _, id := range []string{"on", "off"} {
		label := "com.example." + id
		features[id] = feature(t, root, manifest.Feature{ID: id, Provides: manifest.Provides{
			LaunchAgent: []manifest.LaunchAgent{{Plist: label + ".plist"}},
		}}, map[string]string{label + ".plist": strings.ReplaceAll(agentTemplate, "com.example.trim", label)})
	}

	p, err := Build(features, Selection{Enabled: []string{"on"}}, nil, nil, Env{Roots: walked(t, root), Home: home, GOOS: "darwin"})
	require.NoError(t, err)
	require.Len(t, p.LaunchAgents, 1)
	assert.Equal(t, "com.example.on", p.LaunchAgents[0].Label)
	assert.Equal(t, map[string]string{"com.example.off": filepath.Join(home, "Library/LaunchAgents/com.example.off.plist")}, p.OffAgents)

	p, err = Build(features, Selection{Enabled: []string{"on"}}, nil, nil, Env{Roots: walked(t, root), Home: home, GOOS: "linux"})
	require.NoError(t, err)
	assert.Empty(t, p.LaunchAgents, "launchd is macOS's")
	assert.Empty(t, p.OffAgents)
}

func TestLaunchAgentsRefuseATemplateNamedForAnotherLabel(t *testing.T) {
	root := t.TempDir()
	tests := map[string]string{
		"another label": strings.Replace(agentTemplate, "com.example.trim</string>", "com.example.other</string>", 1),
		"not a plist":   "Label = com.example.trim\n",
	}
	for name, template := range tests {
		t.Run(name, func(t *testing.T) {
			f := feature(t, root, manifest.Feature{ID: "trim", Platforms: []string{"darwin"}, Provides: manifest.Provides{
				LaunchAgent: []manifest.LaunchAgent{{Plist: "com.example.trim.plist"}},
			}}, map[string]string{"com.example.trim.plist": template})
			_, err := Build(map[string]*manifest.Feature{"trim": f}, Selection{Enabled: []string{"trim"}}, nil, nil, Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GOOS: "darwin"})
			require.ErrorIs(t, err, ErrPlan)
		})
	}
}

func TestTwoFeaturesCannotInstallOneLaunchAgent(t *testing.T) {
	root := t.TempDir()
	features := map[string]*manifest.Feature{}
	for _, id := range []string{"one", "two"} {
		features[id] = feature(t, root, manifest.Feature{ID: id, Platforms: []string{"darwin"}, Provides: manifest.Provides{
			LaunchAgent: []manifest.LaunchAgent{{Plist: "com.example.trim.plist"}},
		}}, map[string]string{"com.example.trim.plist": agentTemplate})
	}
	_, err := Build(features, Selection{Enabled: []string{"one", "two"}}, nil, nil, Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GOOS: "darwin"})
	require.ErrorIs(t, err, ErrPlan)
	assert.Contains(t, err.Error(), "both install")
}

func TestAgentRulesJoinInFeatureOrderAndLinkWhereAToolReadsThem(t *testing.T) {
	root := t.TempDir()
	home, gen := filepath.Join(root, "home"), filepath.Join(root, "gen")
	shared := feature(t, root, manifest.Feature{ID: "shared", Provides: manifest.Provides{AgentRules: "home/.claude/CLAUDE.md"}},
		map[string]string{"home/.claude/CLAUDE.md": "# Every agent\n"})
	tool := feature(t, root, manifest.Feature{ID: "tool", Provides: manifest.Provides{
		AgentRules:    "rules.md",
		LinkGenerated: map[string]string{".tool/AGENTS.md": "AGENTS.md"},
	}}, map[string]string{"rules.md": "## This tool only"})
	p, err := Build(map[string]*manifest.Feature{"shared": shared, "tool": tool}, Selection{Enabled: []string{"shared", "tool"}}, nil, nil,
		Env{Roots: walked(t, root), Home: home, GeneratedDir: gen, GOOS: "darwin"})
	require.NoError(t, err)

	rules := generated(t, p, "AGENTS.md")
	assert.Less(t, strings.Index(rules, "# Every agent"), strings.Index(rules, "## This tool only"), "fragments follow the feature order")
	assert.Contains(t, rules, "\n<!-- tool -->\n## This tool only\n", "a fragment follows a comment naming its feature and ends in a newline")
	assert.NotContains(t, rules, "# ---", "a shell-style marker would be a Markdown heading")
	assert.Contains(t, p.Links, Link{Target: filepath.Join(home, ".tool/AGENTS.md"), Source: filepath.Join(gen, "AGENTS.md"), Feature: "tool"})
}

func TestLinkGeneratedRefusals(t *testing.T) {
	tests := []struct {
		name, rel, output, want string
	}{
		{"an output nothing generates", ".tool/RULES.md", "RULES.md", `"RULES.md" is not a generated output`},
		{"a target under Library on macOS", "Library/Application Support/tool/AGENTS.md", "AGENTS.md", "installed as copies on macOS"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			root := t.TempDir()
			f := feature(t, root, manifest.Feature{ID: "tool", Provides: manifest.Provides{LinkGenerated: map[string]string{tt.rel: tt.output}}}, nil)
			_, err := Build(map[string]*manifest.Feature{"tool": f}, Selection{Enabled: []string{"tool"}}, nil, nil,
				Env{Roots: walked(t, root), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: "darwin"})
			require.ErrorIs(t, err, ErrPlan)
			assert.Contains(t, err.Error(), tt.want)
		})
	}
}

func TestHooksArePlannedWithTheirSettings(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	f := feature(t, root, manifest.Feature{ID: "tool",
		Hooks:    manifest.Hooks{Apply: "hooks/apply", Teardown: "hooks/teardown", Sudo: true},
		Check:    manifest.Check{Script: "hooks/check", Timeout: "3s"},
		Settings: map[string]manifest.Setting{"tool.dir": {Type: "path", Env: "TOOL_DIR"}},
	}, map[string]string{"hooks/apply": "#!/bin/sh\n", "hooks/teardown": "#!/bin/sh\n", "hooks/check": "#!/bin/sh\n"})
	for _, rel := range []string{"hooks/apply", "hooks/teardown", "hooks/check"} {
		require.NoError(t, os.Chmod(filepath.Join(f.Dir, rel), 0o755))
	}
	env := Env{Roots: walked(t, root), Home: home, GeneratedDir: filepath.Join(root, "gen"), GOOS: "linux"}
	features := map[string]*manifest.Feature{"tool": f}

	p, err := Build(features, Selection{Enabled: []string{"tool"}}, map[string]any{"tool.dir": "~/data"}, nil, env)
	require.NoError(t, err)
	assert.Equal(t, []string{"tool"}, p.Enabled)
	assert.Equal(t, []Hook{{Feature: "tool", Apply: filepath.Join(f.Dir, "hooks/apply"), Teardown: filepath.Join(f.Dir, "hooks/teardown"),
		Sudo: true, Timeout: manifest.DefaultHookTimeout, Check: filepath.Join(f.Dir, "hooks/check"), CheckTimeout: 3 * time.Second,
		Env: []string{"TOOL_DIR=" + filepath.Join(home, "data")}}}, p.Hooks)

	require.NoError(t, os.Chmod(filepath.Join(f.Dir, "hooks/check"), 0o644))
	_, err = Build(features, Selection{Enabled: []string{"tool"}}, nil, nil, env)
	require.ErrorIs(t, err, ErrPlan)
	assert.Contains(t, err.Error(), "check.script hooks/check is not an executable file")
}

// The repository's own profiles must plan on every platform they reach; CI
// runs the bootstrap test on macOS only, so Linux has no other check.
func TestTheRepositoryProfilesPlanOnEveryPlatform(t *testing.T) {
	repo := manifest.Root{Dir: filepath.Join("..", "..")}
	features, err := manifest.LoadFeatures(repo)
	require.NoError(t, err)
	profiles, err := manifest.LoadProfiles(repo)
	require.NoError(t, err)
	for _, goos := range []string{"darwin", "linux"} {
		for _, name := range slices.Sorted(maps.Keys(profiles)) {
			machine := &manifest.Machine{Profiles: slices.Compact([]string{"base", name})}
			t.Run(goos+"/"+name, func(t *testing.T) {
				result, err := resolve.Resolve(features, profiles, machine, goos)
				require.NoError(t, err)
				root := t.TempDir()
				_, err = Build(features, Selection{Enabled: result.Order, Held: result.Held(features)}, result.Values(), result.PrefLayers,
					Env{Roots: walked(t, repo.Dir), Home: filepath.Join(root, "home"), GeneratedDir: filepath.Join(root, "gen"), GOOS: goos})
				require.NoError(t, err)
			})
		}
	}
}

// tool.helm's export and hook environment, on both platforms the base profile
// reaches; the shell suite that runs its hooks runs on macOS only.
func TestTheBaseProfileNamesHelmsRegistryConfigOnEveryPlatform(t *testing.T) {
	repo := manifest.Root{Dir: filepath.Join("..", "..")}
	features, err := manifest.LoadFeatures(repo)
	require.NoError(t, err)
	profiles, err := manifest.LoadProfiles(repo)
	require.NoError(t, err)
	for _, goos := range []string{"darwin", "linux"} {
		t.Run(goos, func(t *testing.T) {
			result, err := resolve.Resolve(features, profiles, &manifest.Machine{Profiles: []string{"base"}}, goos)
			require.NoError(t, err)
			root := t.TempDir()
			home := filepath.Join(root, "home")
			p, err := Build(features, Selection{Enabled: result.Order, Held: result.Held(features)}, result.Values(), result.PrefLayers,
				Env{Roots: walked(t, repo.Dir), Home: home, GeneratedDir: filepath.Join(root, "gen"), GOOS: goos})
			require.NoError(t, err)
			env := generated(t, p, "env.sh")
			assert.Contains(t, env, `[ -n "${HELM_REGISTRY_CONFIG:-}" ] || HELM_REGISTRY_CONFIG="$HOME"/'.config/helm/registry/config.json'; export HELM_REGISTRY_CONFIG # helm.registry_config`)
			i := slices.IndexFunc(p.Hooks, func(h Hook) bool {
				isHelm := h.Feature == "tool.helm"
				return isHelm
			})
			require.NotEqual(t, -1, i, "tool.helm's check and apply hooks are planned")
			want := "HELM_REGISTRY_CONFIG=" + filepath.Join(home, ".config", "helm", "registry", "config.json")
			assert.Equal(t, []string{want}, p.Hooks[i].Env, "the hooks get the path every shell exports")
		})
	}
}

func TestALinkOrCopyEntryInstallsOnlyTheFilesItsRootOffers(t *testing.T) {
	root := t.TempDir()
	home := filepath.Join(root, "home")
	tool := feature(t, root, manifest.Feature{ID: "tool", Provides: manifest.Provides{
		Link: []string{".config/tool", ".toolrc"},
		Copy: []string{".local/share/tool"},
	}}, map[string]string{
		"home/.config/tool/config":      "",
		"home/.config/tool/sub/more":    "",
		"home/.config/tool/scratch":     "",
		"home/.config/tool/debug.log":   "",
		"home/.toolrc":                  "",
		"home/.local/share/tool/data":   "",
		"home/.local/share/tool/draft":  "",
		"home/.config/tool-other/stray": "",
	})
	in := func(rel string) string {
		name := "features/tool/home/" + rel
		return name
	}
	// As a checkout lists them: the scratch files are untracked, and the log
	// is ignored, so it is in neither list.
	offered := inventory.New(
		[]string{in(".config/tool/config"), in(".config/tool/sub/more"), in(".toolrc"), in(".local/share/tool/data"), in(".config/tool-other/stray")},
		[]string{in(".config/tool/scratch"), in(".local/share/tool/draft")},
	)
	env := Env{Home: home, GeneratedDir: filepath.Join(root, "gen"), GOOS: "linux", Roots: []Root{{Dir: root, Files: offered}}}
	features := map[string]*manifest.Feature{"tool": tool}

	p, err := Build(features, Selection{Enabled: []string{"tool"}}, nil, nil, env)
	require.NoError(t, err)
	var links, copies []string
	for _, l := range p.Links {
		rel, relErr := filepath.Rel(home, l.Target)
		require.NoError(t, relErr)
		links = append(links, filepath.ToSlash(rel))
	}
	for _, c := range p.Copies {
		rel, relErr := filepath.Rel(home, c.Target)
		require.NoError(t, relErr)
		copies = append(copies, filepath.ToSlash(rel))
	}
	assert.Equal(t, []string{".config/tool/config", ".config/tool/sub/more", ".toolrc"}, links)
	assert.Equal(t, []string{".local/share/tool/data"}, copies)
	assert.Equal(t, []string{
		filepath.Join(tool.Dir, "home", ".config", "tool", "scratch"),
		filepath.Join(tool.Dir, "home", ".local", "share", "tool", "draft"),
	}, p.Untracked, "reported, so the owner knows why they are not installed")

	t.Run("an entry git tracks nothing of cannot be planned", func(t *testing.T) {
		untracked := *tool
		untracked.Provides = manifest.Provides{Link: []string{".config/tool/scratch"}}
		_, err := Build(map[string]*manifest.Feature{"tool": &untracked}, Selection{Enabled: []string{"tool"}}, nil, nil, env)
		require.ErrorIs(t, err, ErrPlan)
		assert.ErrorContains(t, err, "tool: .config/tool/scratch: git tracks no file there")
	})
	t.Run("nor one that does not exist", func(t *testing.T) {
		missing := *tool
		missing.Provides = manifest.Provides{Copy: []string{".config/nothing"}}
		_, err := Build(map[string]*manifest.Feature{"tool": &missing}, Selection{Enabled: []string{"tool"}}, nil, nil, env)
		require.ErrorIs(t, err, ErrPlan)
		require.ErrorIs(t, err, os.ErrNotExist)
		assert.ErrorContains(t, err, "tool: .config/nothing: ")
	})
	t.Run("nor a feature outside the roots", func(t *testing.T) {
		elsewhere := Env{Home: home, GOOS: "linux", Roots: []Root{{Dir: filepath.Join(root, "other"), Files: offered}}}
		_, err := Build(features, Selection{Enabled: []string{"tool"}}, nil, nil, elsewhere)
		require.ErrorIs(t, err, ErrPlan)
		assert.ErrorContains(t, err, "is in none of the roots")
	})
}
