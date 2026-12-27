# Bash 3.2 Portability (macOS Default Shell)

macOS ships bash 3.2.57 as `/bin/bash`. Scripts that use `#!/usr/bin/env bash` on macOS get bash 3.2 unless the user has installed a newer bash via Homebrew and placed it first in PATH. Always write for bash 3.2 when targeting macOS CLI users.

## Diagnostic Commands

```bash
# What version are we on?
bash --version

# Find bash-4-isms in a script
grep -nE '\$\{[A-Za-z_]+[,^@]|&>' script.sh

# Find associative arrays
grep -n 'declare -A' script.sh
```

## Feature Table

| Bash 4+ Feature | bash 3.2 Replacement |
|----------------|---------------------|
| `${VAR,,}` — lowercase | `echo "$VAR" \| tr '[:upper:]' '[:lower:]'` |
| `${VAR^^}` — uppercase | `echo "$VAR" \| tr '[:lower:]' '[:upper:]'` |
| `&>/dev/null` — redirect both | `>/dev/null 2>&1` |
| `>&` without preceding digit | `1>&2` or `2>&1` |
| `declare -A` — associative array | Use flat variables or temp files |
| `[[ $str =~ regex ]]` | `echo "$str" \| grep -qE 'pattern'` |
| `shopt -s globstar` (`**`) | `find` command |
| `mapfile` / `readarray` | `while read` loop |
| `;;&` in case (fallthrough) | Duplicate the code or use if/else |
| `${VAR@Q}` — quote | `printf '%q' "$VAR"` |

## Recommended Helper Functions

Include these at the top of bash scripts that need bash-3.2 compat:

```bash
# Case conversion (since ${VAR,,} is bash 4+)
lower() { echo "$1" | tr '[:upper:]' '[:lower:]'; }
upper() { echo "$1" | tr '[:lower:]' '[:upper:]'; }

# Redirect helper (since &> is bash 4+)
# Just use: command >/dev/null 2>&1  (don't wrap, it's already short)
```

## Interactive Prompt Patterns

For terminal wizards, use these bash-3.2-safe patterns:

```bash
# ask() — generic text input with [default] display
ask() {
    printf "\n  \033[0;36m\033[1m▸\033[0m \033[1m%s\033[0m " "$1"
    read -r REPLY
    echo "$REPLY"
}

# confirm() — yes/no with auto-default ([Y/n] = yes, [y/N] = no)
confirm() {
    local prompt="$1"
    local default_yes=true
    if echo "$prompt" | grep -q '\[y/N\]'; then
        default_yes=false
    fi
    printf "\n  \033[0;36m\033[1m▸\033[0m \033[1m%s\033[0m " "$prompt"
    read -r REPLY
    local ans
    ans=$(echo "$REPLY" | tr '[:upper:]' '[:lower:]')
    if [ -z "$ans" ]; then
        $default_yes && return 0 || return 1
    fi
    case "$ans" in
        y|yes) return 0 ;;
        *)     return 1 ;;
    esac
}
```

## Common Error Messages and Their Meaning

| Error | Meaning |
|-------|---------|
| `bad substitution` on `${VAR,,}` | bash 4+ syntax on bash 3.2 |
| `syntax error near unexpected token '>&'` | `&>` redirect on bash 3.2 |
| `declare: -A: invalid option` | Associative array on bash 3.2 |

## Verified Scripts

The following scripts in the hermes-cctv project are verified bash-3.2-clean:
- `setup.sh` — 7-step interactive wizard
- `install.sh` — cross-platform service manager
