package prefs

import (
	"bytes"
	"fmt"
	"os"
	"slices"
	"strings"

	"github.com/BurntSushi/toml"
)

// Entry is one setting a prefs file sets.
type Entry struct {
	Key   string
	Value any
	Line  int // 1-based
}

// ReadFile reads and parses the prefs file at path.
func ReadFile(path string) ([]Entry, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	file, err := Parse(path, data)
	return file, err
}

// Parse reads a prefs file: TOML with one top-level `key = value` per line,
// and blank and comment lines between. Keeping each setting on its own line
// keeps it one reviewable line, and lets adopt rewrite exactly that line.
// path only names the file in errors.
func Parse(path string, data []byte) ([]Entry, error) {
	var entries []Entry
	seen := map[string]int{}
	for i, line := range strings.Split(string(data), "\n") {
		n := i + 1
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		if strings.HasPrefix(trimmed, "[") {
			err := fmt.Errorf("%s:%d: a table header; write a table inline on its key's line, as key = { a = 1 }", path, n)
			return nil, err
		}
		key, value, err := parseLine(line)
		if err != nil {
			err = fmt.Errorf("%s:%d: %w", path, n, err)
			return nil, err
		}
		first, dup := seen[key]
		if dup {
			err = fmt.Errorf("%s:%d: %q is already set on line %d", path, n, key, first)
			return nil, err
		}
		err = CheckValue(value)
		if err != nil {
			err = fmt.Errorf("%s:%d: %s: %w", path, n, key, err)
			return nil, err
		}
		seen[key] = n
		entries = append(entries, Entry{Key: key, Value: value, Line: n})
	}
	return entries, nil
}

// parseLine decodes one `key = value` line. A key of more than one part,
// such as permissions.defaultMode, is refused: TOML reads it as a table
// holding the last part, so the line would stand for the whole table, every
// key of it the line does not name included.
func parseLine(line string) (string, any, error) {
	var one map[string]any
	_, err := toml.Decode(line, &one)
	if err != nil || len(one) != 1 {
		err = fmt.Errorf("each setting is one `key = value` line")
		return "", nil, err
	}
	keyText, _, _, _ := lineParts(line)
	parts := keyParts(keyText)
	if len(parts) > 1 {
		err = fmt.Errorf("%s is a dotted key, which TOML reads as a table; to name one setting whose key holds a dot, quote it, as %s = <value>",
			strings.TrimSpace(keyText), encodeString(strings.Join(parts, ".")))
		return "", nil, err
	}
	var key string
	var value any
	for key, value = range one {
	}
	return key, value, nil
}

// SetLine returns data with the line that sets key giving it value instead:
// the key as it was written and any comment after the value are kept, and
// every other line is left as it was. With table empty, data is a prefs file
// and key one of its top-level keys; otherwise data is a manifest and key is
// set on its own line inside its [table], as a [prefs] override is. path
// only names the file in errors.
func SetLine(path string, data []byte, table, key string, value any) ([]byte, error) {
	if table == "" {
		_, err := Parse(path, data)
		if err != nil {
			return nil, err
		}
	}
	rendered, err := EncodeTOML(value)
	if err != nil {
		err = fmt.Errorf("%s: %s: %w", path, key, err)
		return nil, err
	}
	lines := bytes.Split(data, []byte("\n"))
	current := ""
	for i, raw := range lines {
		line := string(raw)
		trimmed := strings.TrimSpace(line)
		if trimmed == "" || strings.HasPrefix(trimmed, "#") {
			continue
		}
		if strings.HasPrefix(trimmed, "[") {
			current = tableName(trimmed)
			continue
		}
		if current != table {
			continue
		}
		var one map[string]any
		_, err = toml.Decode(line, &one)
		if err != nil || len(one) != 1 {
			continue
		}
		_, ok := one[key]
		if !ok {
			continue
		}
		keyText, _, comment, _ := lineParts(line)
		parts := keyParts(keyText)
		if len(parts) != 1 {
			continue // a dotted key that only begins with key
		}
		lines[i] = []byte(strings.TrimRight(keyText, " \t") + " = " + rendered + comment)
		setLine := bytes.Join(lines, []byte("\n"))
		return setLine, nil
	}
	if table == "" {
		err = fmt.Errorf("%s does not set %q", path, key)
		return nil, err
	}
	err = fmt.Errorf("%s does not set %q on a line of its own in [%s]", path, key, table)
	return nil, err
}

// tableName returns the name of a [table] header line; an array of tables'
// [[name]] header returns a name no [prefs] table has.
func tableName(header string) string {
	if strings.HasPrefix(header, "[[") {
		return header
	}
	code, _, _, _ := lineParts(header) // the text before a comment
	name := strings.TrimSpace(strings.TrimSuffix(strings.TrimPrefix(strings.TrimSpace(code), "["), "]"))
	return name
}

// lineParts splits a TOML line at its first '=' and at the '#' of a trailing
// comment, both outside quoted strings: key is the text before the '=', value
// the text after it, comment the comment with the blanks before it. Without
// an '=', key holds the text before any comment and ok is false.
func lineParts(line string) (key, value, comment string, ok bool) {
	eq, hash := -1, -1
	quote := ""
scan:
	for i := 0; i < len(line); i++ {
		rest := line[i:]
		switch {
		case quote == "":
			switch {
			case strings.HasPrefix(rest, `"""`), strings.HasPrefix(rest, `'''`):
				quote = rest[:3]
				i += 2
			case rest[0] == '"' || rest[0] == '\'':
				quote = rest[:1]
			case rest[0] == '=' && eq < 0:
				eq = i
			case rest[0] == '#':
				hash = i
				break scan
			}
		case rest[0] == '\\' && quote[0] == '"':
			i++ // an escape in a basic string, \" included
		case strings.HasPrefix(rest, quote):
			i += len(quote) - 1
			quote = ""
		}
	}
	end := len(line)
	if hash >= 0 {
		end = hash
	}
	if eq < 0 {
		key = line[:end]
		comment = line[end:]
		return key, "", comment, false
	}
	value = strings.TrimRight(line[eq+1:end], " \t")
	key = line[:eq]
	comment = line[eq+1+len(value):]
	return key, value, comment, true
}

// keyParts splits a TOML key at the dots outside quotes, dropping the quotes
// and the blanks around each part. A bare key is one part, and so is a quoted
// key holding dots.
func keyParts(key string) []string {
	var parts []string
	var part strings.Builder
	quote := byte(0)
	for i := 0; i < len(key); i++ {
		c := key[i]
		switch {
		case quote == 0 && (c == '"' || c == '\''):
			quote = c
		case quote == 0 && c == '.':
			parts = append(parts, strings.TrimSpace(part.String()))
			part.Reset()
		case quote == 0 && (c == ' ' || c == '\t'):
		case quote == '"' && c == '\\' && i+1 < len(key):
			i++
			part.WriteByte(key[i])
		case c == quote:
			quote = 0
		default:
			part.WriteByte(c)
		}
	}
	parts = append(parts, strings.TrimSpace(part.String()))
	return parts
}

// CheckSetting reports why store cannot take key = value. A Muxy setting is
// one leaf: a table would stand for a whole section of its settings file.
// A Claude Code setting is a top-level key of settings.json, so a key that
// holds a dot would be a new key of that name, not one inside an object.
func CheckSetting(store, key string, value any) error {
	if key == "" {
		err := fmt.Errorf("%s: an empty key", store)
		return err
	}
	switch store {
	case "muxy":
		_, isTable := value.(map[string]any)
		if isTable {
			err := fmt.Errorf("muxy: %s is a table; name each setting on its own line, with dotted keys quoted, as \"appearance.dark_theme\" = \"Dracula\"", key)
			return err
		}
	case "claude":
		if strings.Contains(key, ".") {
			err := fmt.Errorf("claude: %q is not a top-level key of settings.json; this store sets top-level keys only, so a key inside an object such as permissions is the machine's own", key)
			return err
		}
	}
	return nil
}

// ParseID splits a setting's <store>:<key> name, as reports, the state file,
// `dotfiles adopt` and [prefs] overrides write it.
func ParseID(id string) (store, key string, err error) {
	store, key, ok := strings.Cut(id, ":")
	stores := Stores()
	if !ok || !slices.Contains(stores, store) {
		err = fmt.Errorf("%q does not name an app setting; write <store>:<key> with a store from %v, as \"muxy:terminal.font_size\"", id, stores)
		return "", "", err
	}
	if key == "" {
		err = fmt.Errorf("%q names no key", id)
		return "", "", err
	}
	return store, key, nil
}
