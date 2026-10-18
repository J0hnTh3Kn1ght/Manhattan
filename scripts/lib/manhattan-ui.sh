# Manhattan-AI shared terminal presentation.
#
# POSIX sh. Source this file; do not execute it.
#
# The palette matches the Manhattan agent CLI so the shell tools and the
# agent read as one product:
#
#   blue    identity, headings, values
#   grey    labels and secondary detail
#   green   success
#   red     failure
#   yellow  warnings
#
# Colour switches itself off when stdout is not a terminal (under systemd,
# in a pipe), when TERM is dumb, when NO_COLOR is set, or when
# MANHATTAN_COLOR=0.

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

mh_colour_wanted() {
    if [ -n "${NO_COLOR+x}" ]; then
        return 1
    fi

    if [ "${MANHATTAN_COLOR:-1}" = "0" ]; then
        return 1
    fi

    if [ ! -t 1 ]; then
        return 1
    fi

    case "${TERM:-dumb}" in
        dumb | "")
            return 1
            ;;
    esac

    return 0
}

_mh_colour_depth() {
    if command -v tput >/dev/null 2>&1; then
        tput colors 2>/dev/null || echo 8
    else
        echo 8
    fi
}

MH_RESET=''
MH_TITLE=''
MH_ACCENT=''
MH_LABEL=''
MH_OK=''
MH_FAIL=''
MH_WARN=''

if mh_colour_wanted; then
    _mh_depth="$(_mh_colour_depth)"

    if [ "${_mh_depth:-8}" -ge 256 ] 2>/dev/null; then
        # DeepSkyBlue1 / SteelBlue1 / grey / muted green, red, gold.
        MH_TITLE="$(printf '\033[1;38;5;39m')"
        MH_ACCENT="$(printf '\033[38;5;75m')"
        MH_LABEL="$(printf '\033[38;5;245m')"
        MH_OK="$(printf '\033[38;5;71m')"
        MH_FAIL="$(printf '\033[38;5;167m')"
        MH_WARN="$(printf '\033[38;5;179m')"
    else
        MH_TITLE="$(printf '\033[1;94m')"
        MH_ACCENT="$(printf '\033[94m')"
        MH_LABEL="$(printf '\033[90m')"
        MH_OK="$(printf '\033[32m')"
        MH_FAIL="$(printf '\033[31m')"
        MH_WARN="$(printf '\033[33m')"
    fi

    MH_RESET="$(printf '\033[0m')"

    unset _mh_depth
fi

# ---------------------------------------------------------------------------
# Status marks
#
# Written as literal characters rather than printf escapes: dash's printf
# understands octal but not \xNN, so hex escapes would print verbatim. A
# non-UTF-8 locale falls back to ASCII so the output stays legible over a
# plain terminal.
# ---------------------------------------------------------------------------

_mh_charmap="$(locale charmap 2>/dev/null || printf 'ANSI_X3.4-1968')"

case "$_mh_charmap" in
    UTF-8 | utf8 | UTF8 | utf-8)
        MH_MARK_OK='✓'
        MH_MARK_FAIL='✗'
        MH_MARK_STEP='●'
        ;;
    *)
        MH_MARK_OK='+'
        MH_MARK_FAIL='x'
        MH_MARK_STEP='*'
        ;;
esac

unset _mh_charmap

# ---------------------------------------------------------------------------
# Output helpers
#
# Values are passed as printf arguments, never interpolated into the format
# string, so a value containing a percent sign cannot become a directive.
# ---------------------------------------------------------------------------

# mh_title <text> [subtitle]
mh_title() {
    printf '\n%s%s%s\n' "$MH_TITLE" "$1" "$MH_RESET"

    if [ $# -ge 2 ] && [ -n "$2" ]; then
        printf '%s%s%s\n' "$MH_LABEL" "$2" "$MH_RESET"
    fi
}

# mh_field <label> <value>  -- aligned two-column detail, as in /status
mh_field() {
    printf '  %s%-14s%s %s%s%s\n' \
        "$MH_LABEL" "$1" "$MH_RESET" \
        "$MH_ACCENT" "$2" "$MH_RESET"
}

# mh_step <text>  -- work starting, mirrors the agent's tool indicator
mh_step() {
    printf '%s%s%s %s\n' "$MH_ACCENT" "$MH_MARK_STEP" "$MH_RESET" "$1"
}

mh_ok() {
    printf '%s%s%s %s\n' "$MH_OK" "$MH_MARK_OK" "$MH_RESET" "$1"
}

mh_fail() {
    printf '%s%s %s%s\n' "$MH_FAIL" "$MH_MARK_FAIL" "$1" "$MH_RESET" >&2
}

mh_warn() {
    printf '%s! %s%s\n' "$MH_WARN" "$1" "$MH_RESET" >&2
}

# mh_note <text>  -- indented secondary line, used under ok/fail/warn
mh_note() {
    printf '  %s%s%s\n' "$MH_LABEL" "$1" "$MH_RESET"
}

mh_blank() {
    printf '\n'
}
