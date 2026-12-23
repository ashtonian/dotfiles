//go:build darwin

package driveexec

import (
	"bytes"
	"context"
	"encoding/xml"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"slices"
	"sort"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

// From <sys/mount.h>, which the syscall package does not export for darwin.
const (
	mntLocal  = 0x00001000 // MNT_LOCAL
	mntNoWait = 2          // MNT_NOWAIT: a hung network mount cannot stall the list
)

// volumesDir is where macOS mounts every volume but the startup disk's.
const volumesDir = "/Volumes/"

// networkFilesystems returns the file systems of network shares, which macOS
// protects with the network-volume grant. Other mounts that are not local,
// such as FUSE ones, may not be protected, so they show no grant.
func networkFilesystems() []string {
	filesystems := []string{"smbfs", "afpfs", "nfs", "webdav"}
	return filesystems
}

// diskutilTimeout bounds one volume's lookup; Disk Arbitration answers in
// well under a second.
const diskutilTimeout = 15 * time.Second

// MountedVolumes returns the volumes mounted under /Volumes that a job reads
// only with a grant: network shares, and local volumes on removable media or
// an external device, disk images and read-only volumes included. Internal
// volumes need none. A local volume whose kind cannot be told counts as
// removable, with the reason in its Note, so a job never starts where it could
// raise a prompt; neither it nor a disk image proves a grant.
func MountedVolumes(ctx context.Context) ([]Volume, error) {
	n, err := syscall.Getfsstat(nil, mntNoWait)
	if err != nil {
		err = fmt.Errorf("listing mounted volumes: %w", err)
		return nil, err
	}
	// Room for volumes mounted since the count.
	mounts := make([]syscall.Statfs_t, n+8)
	n, err = syscall.Getfsstat(mounts, mntNoWait)
	if err != nil {
		err = fmt.Errorf("listing mounted volumes: %w", err)
		return nil, err
	}

	var volumes []Volume
	var kind disk
	shares := networkFilesystems()
	for _, mount := range mounts[:n] {
		path := cString(mount.Mntonname[:])
		if !strings.HasPrefix(path, volumesDir) {
			continue
		}
		local := mount.Flags&mntLocal != 0
		if !local {
			fstype := cString(mount.Fstypename[:])
			share := slices.Contains(shares, fstype)
			volume := Volume{Path: path, Kind: Network, Proves: share}
			if !share {
				volume.Note = "a " + fstype + " mount"
			}
			volumes = append(volumes, volume)
			continue
		}
		kind, err = diskKind(ctx, path)
		if err != nil {
			volumes = append(volumes, Volume{Path: path, Kind: Removable, Note: "its kind is unknown: " + err.Error()})
			continue
		}
		if !kind.external {
			continue
		}
		if kind.diskImage {
			volumes = append(volumes, Volume{Path: path, Kind: Removable, Note: "a disk image"})
			continue
		}
		volumes = append(volumes, Volume{Path: path, Kind: Removable, Proves: true})
	}
	sort.Slice(volumes, func(i, j int) bool {
		less := volumes[i].Path < volumes[j].Path
		return less
	})
	return volumes, nil
}

// disk is what Disk Arbitration says of a volume's disk.
type disk struct {
	// external: on removable media or an external device.
	external bool
	// diskImage: an attached disk image rather than a physical disk.
	diskImage bool
}

// diskKind asks Disk Arbitration, through diskutil, about the disk of the
// volume mounted at path.
func diskKind(ctx context.Context, path string) (disk, error) {
	ctx, cancel := context.WithTimeout(ctx, diskutilTimeout)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/sbin/diskutil", "info", "-plist", path)
	out, err := cmd.Output()
	if err != nil {
		err = fmt.Errorf("diskutil info %s: %w", path, err)
		return disk{}, err
	}
	external, err := plistBool(out, "RemovableMediaOrExternalDevice")
	if err != nil {
		err = fmt.Errorf("diskutil info %s: %w", path, err)
		return disk{}, err
	}
	bus, _, err := plistValue(out, "BusProtocol")
	if err != nil && !errors.Is(err, errNoKey) {
		err = fmt.Errorf("diskutil info %s: %w", path, err)
		return disk{}, err
	}
	kind := disk{external: external, diskImage: bus == "Disk Image"}
	return kind, nil
}

// errNoKey is plistValue's answer for a property list without the key.
var errNoKey = errors.New("no such key")

// plistBool returns the boolean value of key in the top-level dictionary of
// an XML property list.
func plistBool(data []byte, key string) (bool, error) {
	_, element, err := plistValue(data, key)
	if err != nil {
		return false, err
	}
	value, err := plistBoolValue(element, key)
	return value, err
}

// plistValue returns the text and element name of key's value in the
// top-level dictionary of an XML property list: ("Disk Image", "string") or
// ("", "true").
func plistValue(data []byte, key string) (string, string, error) {
	decoder := xml.NewDecoder(bytes.NewReader(data))
	depth := 0
	nextIsValue := false
	for {
		token, err := decoder.Token()
		if errors.Is(err, io.EOF) {
			err = fmt.Errorf("reading %s: %w", key, errNoKey)
			return "", "", err
		}
		if err != nil {
			err = fmt.Errorf("reading %s: %w", key, err)
			return "", "", err
		}
		switch t := token.(type) {
		case xml.StartElement:
			depth++
			// plist > dict > key and its value, at depth 3.
			if depth != 3 {
				continue
			}
			if nextIsValue {
				var text string
				err = decoder.DecodeElement(&text, &t)
				if err != nil {
					err = fmt.Errorf("reading %s: %w", key, err)
					return "", "", err
				}
				return text, t.Name.Local, nil
			}
			if t.Name.Local != "key" {
				continue
			}
			var name string
			err = decoder.DecodeElement(&name, &t)
			if err != nil {
				err = fmt.Errorf("reading %s: %w", key, err)
				return "", "", err
			}
			depth--
			nextIsValue = name == key
		case xml.EndElement:
			depth--
		}
	}
}

func plistBoolValue(element, key string) (bool, error) {
	switch element {
	case "true":
		return true, nil
	case "false":
		return false, nil
	}
	err := fmt.Errorf("reading %s: its value is a <%s>, not a boolean", key, element)
	return false, err
}

// terminalDelivers reports whether sig came from the terminal this launcher
// runs in the foreground of, which delivered it to the command as well:
// passing it on would deliver it twice.
func terminalDelivers(sig os.Signal) bool {
	if sig != syscall.SIGINT && sig != syscall.SIGQUIT {
		return false
	}
	foreground, ok := terminalForeground()
	if !ok {
		return false
	}
	group := syscall.Getpgrp()
	ours := foreground == group
	return ours
}

// terminalForeground returns the foreground process group of the
// controlling terminal, if there is one; a launchd job has none.
func terminalForeground() (int, bool) {
	tty, err := syscall.Open("/dev/tty", syscall.O_RDONLY|syscall.O_CLOEXEC, 0)
	if err != nil {
		return 0, false
	}
	var group int32
	_, _, errno := syscall.Syscall(syscall.SYS_IOCTL, uintptr(tty), uintptr(syscall.TIOCGPGRP),
		uintptr(unsafe.Pointer(&group)))
	// Opened only to ask, so a failed close loses nothing.
	_ = syscall.Close(tty)
	if errno != 0 {
		return 0, false
	}
	foreground := int(group)
	return foreground, true
}

func cString(chars []int8) string {
	var b strings.Builder
	for _, c := range chars {
		if c == 0 {
			break
		}
		b.WriteByte(byte(c))
	}
	text := b.String()
	return text
}
