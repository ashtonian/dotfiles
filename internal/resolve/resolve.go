// Package resolve decides which features a machine enables and what each
// setting's value is, from feature defaults, profiles in order, and the
// machine manifest. App setting overrides follow the same order; package plan
// applies them over the values the features' prefs files give.
package resolve

import (
	"errors"
	"fmt"
	"maps"
	"slices"
	"sort"
	"strings"

	"github.com/ashtonian/dotfiles/internal/manifest"
)

// ErrConflict wraps every resolution failure the manifests cause, so callers
// can tell them from programming errors.
var ErrConflict = errors.New("feature resolution failed")

// Decision records whether a feature is enabled and which layer decided it.
type Decision struct {
	Enabled bool
	// Source is "default", "profile:<name>", "machine", "required by <id>",
	// or "unsupported on <os>".
	Source string
	// Explicit is true when a profile or the machine manifest named the
	// feature, as opposed to its default.
	Explicit bool
}

// Value is a resolved setting value and the layer that set it.
type Value struct {
	Value  any
	Source string
}

// PrefLayer is one manifest's [prefs] table: values for app settings the
// enabled features own, keyed <store>:<key>.
type PrefLayer struct {
	// Source is "profile:<name>" or "machine", as for a setting.
	Source string
	// File is the manifest that holds the table, which adopt rewrites.
	File   string
	Values map[string]any
}

// Result is the outcome of resolution.
type Result struct {
	Decisions map[string]Decision
	// Order lists enabled features with each one after everything it
	// requires; ties break by id.
	Order []string
	// Settings holds every setting declared by an enabled feature that has a
	// value, keyed by setting name.
	Settings map[string]Value
	// Missing lists required settings without a value, per feature. Such a
	// feature is held; see Held.
	Missing map[string][]string
	// PrefLayers are the [prefs] overrides, lowest precedence first: the
	// profiles in order, then the machine manifest. Tables that set nothing
	// are left out.
	PrefLayers []PrefLayer
}

// Resolve applies feature defaults, then each of the machine's profiles in
// order, then the machine's own overrides, for the platform goos.
func Resolve(features map[string]*manifest.Feature, profiles map[string]*manifest.Profile,
	machine *manifest.Machine, goos string) (*Result, error) {
	decisions := make(map[string]Decision, len(features))
	for id, f := range features {
		decisions[id] = Decision{Enabled: f.Default, Source: "default"}
	}

	apply := func(sel manifest.Selection, source string) error {
		for _, id := range sel.Enable {
			_, ok := features[id]
			if !ok {
				err := fmt.Errorf("%w: %s enables unknown feature %q", ErrConflict, source, id)
				return err
			}
			decisions[id] = Decision{Enabled: true, Source: source, Explicit: true}
		}
		for _, id := range sel.Disable {
			_, ok := features[id]
			if !ok {
				err := fmt.Errorf("%w: %s disables unknown feature %q", ErrConflict, source, id)
				return err
			}
			decisions[id] = Decision{Enabled: false, Source: source, Explicit: true}
		}
		return nil
	}
	for _, name := range machine.Profiles {
		p, ok := profiles[name]
		if !ok {
			err := fmt.Errorf("%w: machine.toml names unknown profile %q", ErrConflict, name)
			return nil, err
		}
		err := apply(p.Features, "profile:"+name)
		if err != nil {
			return nil, err
		}
	}
	err := apply(machine.Features, "machine")
	if err != nil {
		return nil, err
	}

	// A shared profile may enable a feature another OS lacks; it is simply
	// inactive here.
	for id, f := range features {
		d := decisions[id]
		if d.Enabled && !f.Supports(goos) {
			decisions[id] = Decision{Enabled: false, Source: "unsupported on " + goos, Explicit: d.Explicit}
		}
	}

	err = pullRequirements(features, decisions, goos)
	if err != nil {
		return nil, err
	}
	err = checkConflicts(features, decisions)
	if err != nil {
		return nil, err
	}
	order, err := dependencyOrder(features, decisions)
	if err != nil {
		return nil, err
	}
	settings, missing, err := resolveSettings(features, profiles, machine, order)
	if err != nil {
		return nil, err
	}
	var layers []PrefLayer
	for _, name := range machine.Profiles {
		p := profiles[name]
		if len(p.Prefs) > 0 {
			layers = append(layers, PrefLayer{Source: "profile:" + name, File: p.Path, Values: p.Prefs})
		}
	}
	if len(machine.Prefs) > 0 {
		layers = append(layers, PrefLayer{Source: "machine", File: machine.Path, Values: machine.Prefs})
	}
	result := &Result{Decisions: decisions, Order: order, Settings: settings, Missing: missing, PrefLayers: layers}
	return result, nil
}

func pullRequirements(features map[string]*manifest.Feature, decisions map[string]Decision, goos string) error {
	queue := enabledIDs(decisions)
	for len(queue) > 0 {
		id := queue[0]
		queue = queue[1:]
		for _, req := range features[id].Requires {
			rf, ok := features[req]
			if !ok {
				err := fmt.Errorf("%w: %s requires unknown feature %q", ErrConflict, id, req)
				return err
			}
			d := decisions[req]
			switch {
			case d.Enabled:
				continue
			case !rf.Supports(goos):
				err := fmt.Errorf("%w: %s requires %s, which does not run on %s", ErrConflict, id, req, goos)
				return err
			case d.Explicit:
				err := fmt.Errorf("%w: %s requires %s, which %s disables", ErrConflict, id, req, d.Source)
				return err
			}
			decisions[req] = Decision{Enabled: true, Source: "required by " + id}
			queue = append(queue, req)
		}
	}
	return nil
}

func checkConflicts(features map[string]*manifest.Feature, decisions map[string]Decision) error {
	for _, id := range enabledIDs(decisions) {
		for _, other := range features[id].Conflicts {
			if decisions[other].Enabled {
				err := fmt.Errorf("%w: %s conflicts with %s; disable one of them", ErrConflict, id, other)
				return err
			}
		}
	}
	return nil
}

// dependencyOrder sorts enabled features so each comes after what it
// requires, deterministically.
func dependencyOrder(features map[string]*manifest.Feature, decisions map[string]Decision) ([]string, error) {
	enabled := enabledIDs(decisions)
	const (
		unvisited = iota
		visiting
		done
	)
	state := make(map[string]int, len(enabled))
	order := make([]string, 0, len(enabled))
	var visit func(id string, path []string) error
	visit = func(id string, path []string) error {
		switch state[id] {
		case done:
			return nil
		case visiting:
			err := fmt.Errorf("%w: requirement cycle: %s", ErrConflict, strings.Join(append(path, id), " -> "))
			return err
		}
		state[id] = visiting
		reqs := slices.Clone(features[id].Requires)
		sort.Strings(reqs)
		for _, req := range reqs {
			err := visit(req, append(path, id))
			if err != nil {
				return err
			}
		}
		state[id] = done
		order = append(order, id)
		return nil
	}
	for _, id := range enabled {
		err := visit(id, nil)
		if err != nil {
			return nil, err
		}
	}
	return order, nil
}

func resolveSettings(features map[string]*manifest.Feature, profiles map[string]*manifest.Profile,
	machine *manifest.Machine, order []string) (map[string]Value, map[string][]string, error) {
	type declared struct {
		feature string
		setting manifest.Setting
	}
	all := map[string]declared{}
	for id, f := range features {
		for name, s := range f.Settings {
			all[name] = declared{id, s}
		}
	}

	values := map[string]Value{}
	for _, id := range order {
		for name, s := range features[id].Settings {
			if s.Default != nil {
				values[name] = Value{Value: s.Default, Source: "default"}
			}
		}
	}
	set := func(src map[string]any, source string) error {
		for _, name := range slices.Sorted(maps.Keys(src)) {
			d, ok := all[name]
			if !ok {
				err := fmt.Errorf("%w: %s sets unknown setting %q", ErrConflict, source, name)
				return err
			}
			err := d.setting.Check(src[name])
			if err != nil {
				err = fmt.Errorf("%w: %s: setting %q: %w", ErrConflict, source, name, err)
				return err
			}
			if slices.Contains(order, d.feature) {
				values[name] = Value{Value: src[name], Source: source}
			}
		}
		return nil
	}
	for _, name := range machine.Profiles {
		err := set(profiles[name].Settings, "profile:"+name)
		if err != nil {
			return nil, nil, err
		}
	}
	err := set(machine.Settings, "machine")
	if err != nil {
		return nil, nil, err
	}

	missing := map[string][]string{}
	for _, id := range order {
		for name, s := range features[id].Settings {
			_, ok := values[name]
			if s.Required && !ok {
				missing[id] = append(missing[id], name)
			}
		}
		sort.Strings(missing[id])
	}
	for id, names := range missing {
		if len(names) == 0 {
			delete(missing, id)
		}
	}
	return values, missing, nil
}

// Values returns the resolved settings' values by name.
func (r *Result) Values() map[string]any {
	values := make(map[string]any, len(r.Settings))
	for name, v := range r.Settings {
		values[name] = v.Value
	}
	return values
}

// Held returns the enabled features apply leaves as they are, each with what
// it waits for: a feature missing a required setting, and a feature that
// requires a held one. Apply installs nothing more for a held feature and
// removes nothing it has installed, which turning the feature off still does.
func (r *Result) Held(features map[string]*manifest.Feature) map[string]string {
	held := map[string]string{}
	for _, id := range r.Order { // requirements come first, so holding propagates forward
		missing, lacks := r.Missing[id]
		if lacks {
			held[id] = "until these settings have values: " + strings.Join(missing, ", ")
			continue
		}
		for _, req := range features[id].Requires {
			_, waits := held[req]
			if waits {
				held[id] = "until " + req + ", which it requires, can run"
				break
			}
		}
	}
	return held
}

func enabledIDs(decisions map[string]Decision) []string {
	var ids []string
	for id, d := range decisions {
		if d.Enabled {
			ids = append(ids, id)
		}
	}
	sort.Strings(ids)
	return ids
}
