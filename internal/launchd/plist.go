// Package launchd reads LaunchAgent property lists and registers them with
// the user's launchd GUI domain through launchctl.
package launchd

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"strings"
)

// Job is what dotfiles needs from a LaunchAgent's property list.
type Job struct {
	Label             string
	StandardOutPath   string
	StandardErrorPath string
	// KeepAlive is set when launchd keeps the job running (KeepAlive is true
	// or a dictionary of conditions): a service, which a reload restarts,
	// rather than a job that runs on a schedule and exits.
	KeepAlive bool
}

// Read parses an XML property list with a dictionary at its root.
func Read(data []byte) (Job, error) {
	var job Job
	dec := xml.NewDecoder(bytes.NewReader(data))
	expectStartErr := expectStart(dec, "plist")
	if expectStartErr != nil {
		return job, expectStartErr
	}
	expectStartErr = expectStart(dec, "dict")
	if expectStartErr != nil {
		return job, expectStartErr
	}
	strs := map[string]*string{"Label": &job.Label, "StandardOutPath": &job.StandardOutPath, "StandardErrorPath": &job.StandardErrorPath}
	for {
		tok, err := nextElement(dec)
		if err != nil {
			return job, err
		}
		end, ok := tok.(xml.EndElement)
		if ok && end.Name.Local == "dict" {
			return job, nil
		}
		start, ok := tok.(xml.StartElement)
		if !ok || start.Name.Local != "key" {
			err = fmt.Errorf("property list: want <key> in the root dictionary, got %v", tok)
			return job, err
		}
		var key string
		err = dec.DecodeElement(&key, &start)
		if err != nil {
			err = fmt.Errorf("property list: %w", err)
			return job, err
		}
		tok, err = nextElement(dec)
		if err != nil {
			return job, err
		}
		value, ok := tok.(xml.StartElement)
		if !ok {
			err = fmt.Errorf("property list: key %q has no value", key)
			return job, err
		}
		dst, ok := strs[key]
		if ok {
			if value.Name.Local != "string" {
				err = fmt.Errorf("property list: %s is <%s>, want <string>", key, value.Name.Local)
				return job, err
			}
			err = dec.DecodeElement(dst, &value)
			if err != nil {
				err = fmt.Errorf("property list: %s: %w", key, err)
				return job, err
			}
			continue
		}
		if key == "KeepAlive" {
			job.KeepAlive = value.Name.Local == "true" || value.Name.Local == "dict"
		}
		err = dec.Skip()
		if err != nil {
			err = fmt.Errorf("property list: %s: %w", key, err)
			return job, err
		}
	}
}

// nextElement returns the next start or end element, skipping whitespace,
// comments, the XML declaration and the DOCTYPE.
func nextElement(dec *xml.Decoder) (xml.Token, error) {
	for {
		tok, err := dec.Token()
		if errors.Is(err, io.EOF) {
			err = errors.New("property list: ends inside the root dictionary")
			return nil, err
		}
		if err != nil {
			err = fmt.Errorf("property list: %w", err)
			return nil, err
		}
		switch t := tok.(type) {
		case xml.StartElement, xml.EndElement:
			return t, nil
		case xml.CharData:
			text := strings.TrimSpace(string(t))
			if text != "" {
				err = fmt.Errorf("property list: unexpected text %q", text)
				return nil, err
			}
		}
	}
}

func expectStart(dec *xml.Decoder, name string) error {
	tok, err := nextElement(dec)
	if err != nil {
		return err
	}
	start, ok := tok.(xml.StartElement)
	if !ok || start.Name.Local != name {
		err = fmt.Errorf("property list: want <%s>, got %v", name, tok)
		return err
	}
	return nil
}

// isContainer reports whether a property list element holds other elements.
func isContainer(element string) bool {
	switch element {
	case "plist", "dict", "array":
		return true
	}
	return false
}

// Definition fingerprints what launchd reads from a property list: its
// elements, attributes and values, without comments, the XML declaration, the
// DOCTYPE, or the whitespace that only lays elements out. Two plists with one
// definition run the same job, so a change to a template's comments needs no
// reload.
func Definition(data []byte) (string, error) {
	dec := xml.NewDecoder(bytes.NewReader(data))
	sum := sha256.New()
	var open []string
	for {
		tok, err := dec.Token()
		if errors.Is(err, io.EOF) {
			if len(open) > 0 {
				err = errors.New("property list: ends inside <" + open[len(open)-1] + ">")
				return "", err
			}
			definition := hex.EncodeToString(sum.Sum(nil))
			return definition, nil
		}
		if err != nil {
			err = fmt.Errorf("property list: %w", err)
			return "", err
		}
		switch t := tok.(type) {
		case xml.StartElement:
			open = append(open, t.Name.Local)
			sum.Write([]byte("<" + t.Name.Local))
			for _, a := range t.Attr {
				sum.Write(fmt.Appendf(nil, " %s=%q", a.Name.Local, a.Value))
			}
			sum.Write([]byte{'>'})
		case xml.EndElement:
			open = open[:len(open)-1]
			sum.Write([]byte("</" + t.Name.Local + ">"))
		case xml.CharData:
			// Text between a container's elements lays them out; inside any
			// other element (key, string, integer, real, date, data) it is a value.
			if len(open) > 0 && !isContainer(open[len(open)-1]) {
				sum.Write(fmt.Appendf(nil, "%q", string(t)))
			}
		}
	}
}
