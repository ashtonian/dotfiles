# Finder and the macOS clipboard. shell.zsh also runs on Linux.
[[ $OSTYPE == darwin* ]] || return 0

# Toggle hidden items. Finder also has Command-Shift-Period.
alias showfiles='defaults write com.apple.finder AppleShowAllFiles -bool true && killall Finder'
alias hidefiles='defaults write com.apple.finder AppleShowAllFiles -bool false && killall Finder'

# Open this directory, reveal a file, preview a file or browse mounted volumes.
alias finder_here='open .'
alias finder_reveal='open -R'
alias finder_preview='qlmanage -p'
alias finder_volumes='open /Volumes'

# Copy the working directory without a trailing newline.
alias copycwd='print -rn -- "$PWD" | pbcopy'

# Reveal the repository root from anywhere inside a working tree.
finder_repo() {
    local root
    root=$(command git rev-parse --show-toplevel) || return 1
    command open "$root"
}

# Enter the front Finder window's folder. Recents may have no filesystem path.
finder_cd() {
    local folder
    folder=$(command osascript -e 'tell application "Finder" to get POSIX path of (target of front Finder window as alias)') || return 1
    [[ "$folder" == /* && -d "$folder" ]] || return 1
    builtin cd -- "$folder"
}
