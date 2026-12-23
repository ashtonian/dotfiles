# shellcheck shell=bash
# machine_setting VAR: a setting's value on this machine, as `dotfiles apply`
# generated it into env.sh. Read in a subshell, so the other settings stay out
# of the caller's environment. LaunchAgents do not load env.sh, so a script
# they run reads its settings this way.
machine_setting() {
    local generated="$HOME/.config/dotfiles/generated/env.sh"
    (
        # shellcheck source=/dev/null
        if [[ -r "$generated" ]]; then . "$generated" >/dev/null 2>&1; fi
        printf '%s' "${!1:-}"
    )
}

# machine_setting_required VAR: the value env.sh gives VAR, for a setting whose
# default must not stand in for a value that could not be read. Every generated
# env.sh carries every setting of the machine's features, the default included,
# so one that lacks VAR was not read. Status 1 then, with the reason on stderr.
machine_setting_required() {
    local generated="$HOME/.config/dotfiles/generated/env.sh"
    if [[ ! -r "$generated" ]]; then
        echo "$generated cannot be read" >&2
        return 1
    fi
    (
        unset -v "$1"
        # shellcheck source=/dev/null
        if ! . "$generated" >/dev/null 2>&1; then
            echo "$generated could not be loaded" >&2
            exit 1
        fi
        if [[ -z "${!1+set}" ]]; then
            echo "$generated does not set $1" >&2
            exit 1
        fi
        printf '%s' "${!1}"
    )
}
