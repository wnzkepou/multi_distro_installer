ZINIT_HOME="${XDG_DATA_HOME:-${HOME}/.local/share}/zinit/zinit.git"
if [[ ! -d "$ZINIT_HOME" ]]; then
    mkdir -p "$(dirname "$ZINIT_HOME")" && git clone --depth=1 https://github.com/zdharma-continuum/zinit.git "$ZINIT_HOME" || {
        print -u2 "Failed to install Zinit; check your network connection and GitHub access."
        return 1
    }
fi
source "$ZINIT_HOME/zinit.zsh" || return 1

zinit wait lucid for \
    atinit"ZINIT[COMPINIT_OPTS]=-C; zicompinit; zicdreplay" \
    zdharma-continuum/fast-syntax-highlighting \
    blockf \
    zsh-users/zsh-completions \
    atload"!_zsh_autosuggest_start" \
    zsh-users/zsh-autosuggestions

HISTFILE="${ZDOTDIR:-$HOME}/.zsh_history"
HISTSIZE=50000
SAVEHIST=50000
setopt EXTENDED_HISTORY SHARE_HISTORY HIST_EXPIRE_DUPS_FIRST HIST_IGNORE_DUPS HIST_IGNORE_SPACE

bindkey -e
autoload -Uz up-line-or-beginning-search down-line-or-beginning-search
zle -N up-line-or-beginning-search
zle -N down-line-or-beginning-search
bindkey "^[[A" up-line-or-beginning-search
bindkey "^[[B" down-line-or-beginning-search

export PATH="$HOME/.local/bin:$PATH"
alias ll='ls -lah'
case "$(uname -s)" in
    Darwin)
        alias ls='ls -G'
        ;;
    Linux|MINGW*|MSYS*)
        alias ls='ls --color=auto'
        alias grep='grep --color=auto'
        ;;
esac

if command -v starship >/dev/null 2>&1; then
    eval "$(starship init zsh)"
fi
