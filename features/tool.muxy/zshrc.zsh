# Muxy at the prompt (feature tool.muxy).

# muxy: on its own, open the desktop app with its spinners turning; with
# arguments, the command line tool (`command muxy` is that tool's terminal UI).
# Muxy stops the spinners beside working agents while macOS's Reduce Motion is
# on, and has no setting of its own for it (2.7.1). AppKit takes reduceMotion
# from an app's arguments ahead of the system's value, so this changes Muxy
# alone. Over SSH there is no screen to open the app on.
muxy() {
  if (( $# )) || [[ -n ${SSH_CONNECTION-} ]]; then
    command muxy "$@"
    return
  fi
  # A Muxy started without arguments keeps its spinners still: open brings it
  # forward and drops the arguments. The server host has arguments, so it never
  # matches.
  if pgrep -U $UID -f 'Contents/MacOS/muxy-app$' >/dev/null; then
    print -u2 -- "muxy: Muxy is already open with its spinners still; quit it and run muxy again (terminals keep running)"
  fi
  open -b com.muxy.app --args -reduceMotion 0
}
