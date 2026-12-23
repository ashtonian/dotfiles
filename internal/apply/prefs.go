package apply

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/ashtonian/dotfiles/internal/plan"
	"github.com/ashtonian/dotfiles/internal/prefs"
)

// PrefStore reads and writes one app's settings a key at a time; package
// prefs has the stores.
type PrefStore interface {
	// Get returns key's current value, and false when it has none.
	Get(ctx context.Context, key string) (value any, ok bool, err error)
	// Set gives key value. An error wrapping prefs.ErrNotApplied means the
	// value was saved and the running app did not take it.
	Set(ctx context.Context, key string, value any) error
	// Unset returns key to the app's default.
	Unset(ctx context.Context, key string) error
}

// pref converges one app setting. An app setting always has some value, so
// unlike a managed copy there is no "nothing there yet" to tell apply's own
// work from the owner's: the first run sets it and records the value it
// replaced, for teardown to put back. After that, a value that is no longer
// what apply set was changed here, and is left for the owner; a plan that
// wants another value (the repository, a profile or the machine manifest
// moved on) is set. A store that fails is a problem for this setting only.
func (r *runner) pref(ctx context.Context, p plan.Pref) error {
	id := p.ID()
	if r.held(p.Feature) {
		carry(r.next.Prefs, r.prev.Prefs, id)
		return nil
	}
	store, ok := r.env.Prefs[p.Store]
	if !ok {
		err := fmt.Errorf("apply: no store for %s", id)
		return err
	}
	want, err := prefs.EncodeJSON(p.Value)
	if err != nil {
		err = fmt.Errorf("apply: %s: %w", id, err)
		return err
	}
	prev, hadPrev := r.prev.Prefs[id]
	keepPrevious := func() {
		if hadPrev {
			r.next.Prefs[id] = prev
		} else {
			delete(r.next.Prefs, id)
		}
	}

	live, present, err := store.Get(ctx, p.Key)
	if err != nil {
		ctxErr := ctx.Err()
		if ctxErr != nil {
			return ctxErr
		}
		r.problem(id, "reading it: "+err.Error())
		keepPrevious()
		return nil
	}
	record := PrefRecord{Want: want, Previous: prev.Previous, HadPrevious: prev.HadPrevious}
	if !hadPrev && present {
		record.Previous, err = prefs.EncodeJSON(live)
		if err != nil {
			err = fmt.Errorf("apply: %s: %w", id, err)
			return err
		}
		record.HadPrevious = true
	}

	// Whether the app still holds what the last run read back after setting it.
	asRecorded := present && rawEqual(live, prev.Value)
	switch {
	case present && prefs.Equal(live, p.Value):
		record.Value, err = prefs.EncodeJSON(live)
		if err != nil {
			err = fmt.Errorf("apply: %s: %w", id, err)
			return err
		}
		r.next.Prefs[id] = record
		return nil
	case hadPrev && !prev.Pending && bytes.Equal(prev.Want, want) && asRecorded:
		// What the app stored for this value, read back when apply set it.
		record.Value = prev.Value
		r.next.Prefs[id] = record
		return nil
	case hadPrev && !prev.Pending && !asRecorded:
		setTo := prev.Want
		if len(setTo) == 0 {
			setTo = prev.Value // a version 1 record: Value is what apply set
		}
		r.problem(id, fmt.Sprintf("changed here since dotfiles set it (now %s); keep it with `dotfiles adopt %s`, or set it back to %s",
			describe(live, present), id, oneLine(setTo)))
		keepPrevious()
		return nil
	}

	kind := "pref"
	if hadPrev && len(prev.Want) > 0 {
		kind = "update-pref" // unchanged since apply set it; the plan's value moved on
	}
	detail := fmt.Sprintf("%s (was %s)", want, describe(live, present))
	if r.dryRun {
		r.act(kind, id, detail)
		return nil
	}

	// The earlier value reaches the state file before the app's setting
	// changes, so teardown can put it back even if this run stops here.
	pending := record
	pending.Want, pending.Value, pending.Pending = prev.Want, prev.Value, true
	r.next.Prefs[id] = pending
	err = r.checkpoint()
	if err != nil {
		return err
	}
	err = store.Set(ctx, p.Key, p.Value)
	if err != nil {
		ctxErr := ctx.Err()
		if ctxErr != nil {
			return ctxErr
		}
		if !errors.Is(err, prefs.ErrNotApplied) {
			// The pending record stays: a store can fail after the app took
			// the value (a timeout after the save), and the record then holds
			// the only copy of the earlier one. The next run sets it again.
			r.problem(id, "setting it: "+err.Error())
			return nil
		}
		r.problem(id, err.Error()+"; restart the app to load it")
	}
	stored, has, err := store.Get(ctx, p.Key)
	if err != nil {
		ctxErr := ctx.Err()
		if ctxErr != nil {
			return ctxErr
		}
		r.problem(id, "set, but reading back what the app stored failed, so the next run sets it again: "+err.Error())
		r.act(kind, id, detail)
		return nil
	}
	if !has {
		r.problem(id, "set, but the app shows no value for it afterwards, so the next run sets it again")
		r.act(kind, id, detail)
		return nil
	}
	record.Value, err = prefs.EncodeJSON(stored)
	if err != nil {
		err = fmt.Errorf("apply: %s: %w", id, err)
		return err
	}
	if !prefs.Equal(stored, p.Value) {
		detail += "; the app stored " + string(record.Value)
	}
	r.act(kind, id, detail)
	r.next.Prefs[id] = record
	return nil
}

// teardownPrefs puts back the value each setting had before apply set it,
// for the settings no enabled feature owns any more, when the setting still
// has the value apply gave it. While the app is not available (uninstalled,
// or its bundle swapped mid-update) nothing can be put back, and the record,
// the only copy of the earlier value, waits for a later run; `dotfiles
// forget` drops it once the app is gone for good.
func (r *runner) teardownPrefs(ctx context.Context) error {
	p := r.plan
	want := make(map[string]bool, len(p.Prefs))
	for _, pr := range p.Prefs {
		want[pr.ID()] = true
	}
	for _, id := range sortedKeys(r.prev.Prefs) {
		if want[id] {
			continue
		}
		err := ctx.Err()
		if err != nil {
			return err
		}
		rec := r.prev.Prefs[id]
		name, key, _ := strings.Cut(id, ":")
		earlier := "no value"
		if rec.HadPrevious {
			earlier = oneLine(rec.Previous)
		}
		store, ok := r.env.Prefs[name]
		if !ok {
			r.problem(id, "set by an earlier dotfiles through a store this build does not have, so it was left as it is")
			continue
		}
		live, present, err := store.Get(ctx, key)
		if errors.Is(err, prefs.ErrUnavailable) {
			r.wait(id, fmt.Sprintf("%s, so its value from before dotfiles, %s, waits to be put back; if the app is gone for good, `dotfiles forget %s` drops it", err, earlier, id))
			r.next.Prefs[id] = rec
			continue
		}
		if err != nil {
			ctxErr := ctx.Err()
			if ctxErr != nil {
				return ctxErr
			}
			r.problem(id, "no longer managed, and reading it to put back its earlier value failed: "+err.Error())
			r.next.Prefs[id] = rec // try again next run
			continue
		}
		if (rec.HadPrevious && present && rawEqual(live, rec.Previous)) || (!rec.HadPrevious && !present) {
			continue // it has its earlier value: never changed, or put back by a run that stopped before saving
		}
		asRecorded := present && rawEqual(live, rec.Value)
		if !rec.Pending && !asRecorded {
			r.problem(id, "no longer managed, but changed since dotfiles set it, so it was left as it is")
			continue
		}
		if !r.dryRun {
			err = restore(ctx, store, key, rec)
			if err != nil && !errors.Is(err, prefs.ErrNotApplied) {
				ctxErr := ctx.Err()
				if ctxErr != nil {
					return ctxErr
				}
				r.problem(id, "no longer managed, and putting back its earlier value failed: "+err.Error())
				r.next.Prefs[id] = rec
				continue
			}
		}
		r.act("restore-pref", id, earlier)
	}
	return nil
}

func restore(ctx context.Context, store PrefStore, key string, rec PrefRecord) error {
	if !rec.HadPrevious {
		err := store.Unset(ctx, key)
		return err
	}
	previous, err := prefs.DecodeJSON(rec.Previous)
	if err != nil {
		err = fmt.Errorf("reading the recorded value: %w", err)
		return err
	}
	err = store.Set(ctx, key, previous)
	return err
}

// oneLine renders a value the state recorded on one line: the state file is
// indented, and so is every value read back from it.
func oneLine(recorded json.RawMessage) string {
	var b bytes.Buffer
	err := json.Compact(&b, recorded)
	if err != nil {
		line := string(recorded)
		return line
	}
	line := b.String()
	return line
}

// rawEqual compares a live value with one the state recorded.
func rawEqual(live any, recorded json.RawMessage) bool {
	v, err := prefs.DecodeJSON(recorded)
	equal := err == nil && prefs.Equal(live, v)
	return equal
}

func describe(v any, present bool) string {
	if !present {
		return "no value"
	}
	b, err := prefs.EncodeJSON(v)
	if err != nil {
		text := fmt.Sprint(v)
		return text
	}
	encoded := string(b)
	return encoded
}
