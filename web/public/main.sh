#!/usr/bin/env bash
# GBOX_MAIN_INSTALLER
# gbox interactive tree-view installer — fetched and launched by install.sh
# Compatible with macOS bash 3.2+ and Linux bash 4+.

set -euo pipefail

if [ -z "${HOME:-}" ]; then
  printf 'gbox setup: HOME must be set\n' >&2
  exit 1
fi

GBOX_REPO_URL="${GBOX_REPO_URL:-git+https://github.com/Astexlabs/gbox.git}"
GBOX_LOCAL_SRC="${GBOX_LOCAL_SRC:-}"
REX_APP_BIN="/Applications/Rex.app/Contents/Helpers/Rex Server.rex/Contents/MacOS/rex"
LOCAL_BIN="$HOME/.local/bin"

YES=0
DRY_RUN=0
DEMO=0
OS_NAME="${GBOX_INSTALL_OS:-$(uname -s | sed 's/Darwin/macOS/')}"
ARCH_NAME="${GBOX_INSTALL_ARCH:-$(uname -m)}"
HELP=0

while [ $# -gt 0 ]; do
  case "$1" in
    -y|--yes|--non-interactive) YES=1 ;;
    --dry-run) DRY_RUN=1 ;;
    --demo) DEMO=1 ;;
    --base-url|--local-src|--base-url=*|--local-src=*)
      flag=${1%%=*}
      case "$1" in
        *=*) value=${1#*=} ;;
        *) value=${2:-} ;;
      esac
      case "$value" in
        ''|-*) printf 'gbox setup: %s requires a value\n' "$flag" >&2; exit 2 ;;
      esac
      if [ "$flag" = "--local-src" ]; then
        GBOX_LOCAL_SRC="$value"
      fi
      case "$1" in *=*) ;; *) shift ;; esac
      ;;
    -h|--help) HELP=1 ;;
    *) printf 'gbox setup: unknown option: %s\n' "$1" >&2; exit 2 ;;
  esac
  shift
done

if [ "$HELP" -eq 1 ]; then
  cat <<'EOF'
gbox interactive setup (main.sh)

Options:
  -y, --yes             Non-interactive install with recommended defaults
      --non-interactive Alias for --yes
      --dry-run         Inspect system only; make no changes
      --demo            Sandboxed visual demo (interactive tree, zero changes)
      --base-url URL    Override the bootstrap download URL (install.sh)
      --local-src PATH  Install gbox from a local directory instead of GitHub
  -h, --help            Show this help message
EOF
  exit 0
fi

export PATH="$LOCAL_BIN:/opt/homebrew/bin:/usr/local/bin:$PATH"

# ── Website Color Palette (Heatwave + Ink) ────────────────────────────────────
# Matches web/app/globals.css & web/app/page.tsx:
#   bg #101210 · ink #ececea · line #3a3446
#   heatwave: #d2a4df -> #a3b5ef -> #7771ee -> #536dbc -> #293b7d

IS_TTY=0
USE_COLOR=0
LIVE=0
HIDE_CURSOR="" SHOW_CURSOR=""
if [ -t 0 ] && [ -t 1 ] && [ "${TERM:-}" != "dumb" ]; then
  IS_TTY=1
  if [ "$YES" -eq 0 ] && [ "$DRY_RUN" -eq 0 ]; then
    LIVE=1
    HIDE_CURSOR=$'\033[?25l'
    SHOW_CURSOR=$'\033[?25h'
  fi
fi
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
  USE_COLOR=1
fi

if [ "$USE_COLOR" -eq 1 ]; then
  RST=$'\033[0m'
  BOLD=$'\033[1m'
  DIM=$'\033[2m'
  INK=$'\033[38;2;236;236;234m'
  MUTED=$'\033[38;2;148;150;158m'
  LINE=$'\033[38;2;58;52;70m'
  HW1=$'\033[38;2;210;164;223m'   # #d2a4df orchid lilac
  HW2=$'\033[38;2;163;181;239m'   # #a3b5ef soft sky lavender
  HW3=$'\033[38;2;119;113;238m'   # #7771ee electric violet
  HW4=$'\033[38;2;83;109;188m'    # #536dbc periwinkle
  HW5=$'\033[38;2;41;59;125m'     # #293b7d deep indigo
  PILL=$'\033[48;2;236;236;234m\033[38;2;16;18;15m\033[1m'
  PILL_VIOLET=$'\033[48;2;119;113;238m\033[38;2;255;255;255m\033[1m'
  GREEN=$'\033[38;2;118;214;156m'
  YELLOW=$'\033[38;2;238;199;113m'
  RED=$'\033[38;2;238;113;128m'
else
  RST="" BOLD="" DIM="" INK="" MUTED="" LINE=""
  HW1="" HW2="" HW3="" HW4="" HW5="" PILL="" PILL_VIOLET=""
  GREEN="" YELLOW="" RED=""
fi

ORIG_STTY=""
ACTIVE_PID=""
ACTIVE_GROUP=0
ACTIVE_LOG=""
TS_PROMPT=0
TS_INPUT_LEN=0
REDRAW=0
SUSPENDED=0

restore_tty() {
  if [ -n "$ORIG_STTY" ]; then
    stty "$ORIG_STTY" 2>/dev/null || true
    printf '%s%s' "$SHOW_CURSOR" "$RST"
  fi
}

start_tty() {
  stty -echo -icanon min 1 time 0 2>/dev/null || return 1
  if [ "$TS_PROMPT" -eq 1 ]; then
    stty intr undef 2>/dev/null || return 1
  fi
  printf '%s' "$HIDE_CURSOR"
}

suspend_tty() {
  # Bash 3.2 can re-enter the TSTP trap while processing CONT.
  [ "$SUSPENDED" -eq 0 ] || return 0
  SUSPENDED=1
  restore_tty
  kill -STOP "$$"
  SUSPENDED=0
}

remove_action_log() {
  if [ -n "$ACTIVE_LOG" ]; then
    rm -f -- "$ACTIVE_LOG" || true
    ACTIVE_LOG=""
  fi
}

cleanup_tty() {
  trap '' INT TERM HUP QUIT
  restore_tty
  if [ -n "$ACTIVE_PID" ]; then
    local target="$ACTIVE_PID"
    if [ "$ACTIVE_GROUP" -eq 1 ]; then
      target="-$ACTIVE_PID"
    fi
    if kill -TERM -- "$target" 2>/dev/null; then
      sleep 0.1
      kill -KILL -- "$target" 2>/dev/null || true
    fi
    wait "$ACTIVE_PID" 2>/dev/null || true
    ACTIVE_PID=""
  fi
  remove_action_log
}

trap cleanup_tty EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP
trap 'exit 131' QUIT

if [ "$LIVE" -eq 1 ]; then
  if ! ORIG_STTY=$(stty -g 2>/dev/null) || ! start_tty; then
    printf 'gbox setup: cannot configure terminal input\n' >&2
    exit 1
  fi
  trap 'REDRAW=1' WINCH
  trap suspend_tty TSTP
  trap 'start_tty || exit 1; REDRAW=1' CONT
fi

TERM_COLS=80
TERM_ROWS=24

read_terminal_size() {
  local rows="" cols=""
  if [ -t 0 ]; then
    read -r rows cols <<< "$(stty size 2>/dev/null || true)"
  elif [ -t 1 ]; then
    read -r rows cols <<< "$(stty size 2>/dev/null </dev/tty || true)"
  fi
  case "$cols" in
    ''|0|*[!0-9]*) cols=$(tput cols 2>/dev/null || true) ;;
  esac
  case "$cols" in
    ''|0|*[!0-9]*) cols="${COLUMNS:-80}" ;;
  esac
  case "$cols" in
    ''|0|*[!0-9]*) cols=80 ;;
  esac
  case "$rows" in
    ''|0|*[!0-9]*) rows=$(tput lines 2>/dev/null || true) ;;
  esac
  case "$rows" in
    ''|0|*[!0-9]*) rows=24 ;;
  esac
  TERM_COLS=$((10#$cols))
  TERM_ROWS=$((10#$rows))
}

CLIPPED_LINE=""

clip_line_to_var() {
  local LC_ALL=C
  local line="$1" out="" glyph size width
  local remaining=$((TERM_COLS - 1))
  local sgr=$'^\033\\[[0-9;]*m'
  local ascii='^[ -~]+'
  while [ -n "$line" ] && [ "$remaining" -gt 0 ]; do
    if [[ "$line" =~ $sgr ]]; then
      out="$out${BASH_REMATCH[0]}"
      line="${line:${#BASH_REMATCH[0]}}"
      continue
    fi
    if [[ "$line" =~ $ascii ]]; then
      size=${#BASH_REMATCH[0]}
      [ "$size" -le "$remaining" ] || size=$remaining
      out="$out${line:0:size}"
      line="${line:size}"
      remaining=$((remaining - size))
      continue
    fi
    width=1
    size=1
    case "${line:0:1}" in
      [$'\xc2'-$'\xdf']) size=2 ;;
      [$'\xe0'-$'\xef']) size=3 ;;
      [$'\xf0'-$'\xf4']) size=4 ;;
      [[:cntrl:]]|[$'\x80'-$'\xff']) width=0 ;;
    esac
    glyph="${line:0:size}"
    if [ "$size" -gt 1 ]; then
      if [ "${#glyph}" -ne "$size" ] || [[ "${glyph:1}" = *[!$'\x80'-$'\xbf']* ]]; then
        line="${line:1}"
        continue
      fi
      # Budget two cells for Unicode outside the renderer's single-cell glyphs.
      case "$glyph" in
        $'\xe2'[$'\xa0'-$'\xa3']?|·|—|→|←|↑|↓|◆|❯|▾|▸|✓|✗|●|◐|○|▄|█|▀|▐|▌|─|│|├|└|╭|╮|╰|╯) ;;
        *) width=2 ;;
      esac
    fi
    [ "$width" -le "$remaining" ] || break
    if [ "$width" -gt 0 ]; then
      out="$out$glyph"
      remaining=$((remaining - width))
    fi
    line="${line:size}"
  done
  CLIPPED_LINE="${out}${RST}"
}

clip_line() {
  clip_line_to_var "$1"
  printf '%s' "$CLIPPED_LINE"
}

FRAME_BUF=""
FRAME_LINES=0

buf_line() {
  local line newline=$'\n'
  local format="$1" arg
  shift
  local args=()
  for arg in "$@"; do
    args+=("${arg//$newline/ }")
  done
  if [ "$#" -gt 0 ]; then
    printf -v line "$format" "${args[@]}"
  else
    printf -v line "$format"
  fi
  local clear_eol=""
  [ "$LIVE" -eq 1 ] && clear_eol=$'\033[K'
  while [[ "$line" == *"$newline"* ]]; do
    clip_line_to_var "${line%%"$newline"*}"
    FRAME_BUF="${FRAME_BUF}${CLIPPED_LINE}${clear_eol}${newline}"
    FRAME_LINES=$((FRAME_LINES + 1))
    line="${line#*"$newline"}"
  done
  if [ -n "$line" ]; then
    clip_line_to_var "$line"
    FRAME_BUF="${FRAME_BUF}${CLIPPED_LINE}${clear_eol}"
  fi
}

print_line() {
  local line newline=$'\n'
  local format="$1" arg
  shift
  local args=()
  for arg in "$@"; do
    args+=("${arg//$newline/ }")
  done
  if [ "$#" -gt 0 ]; then
    printf -v line "$format" "${args[@]}"
  else
    printf -v line "$format"
  fi
  while [[ "$line" == *"$newline"* ]]; do
    clip_line "${line%%"$newline"*}"
    printf '\n'
    line="${line#*"$newline"}"
  done
  if [ -n "$line" ]; then
    clip_line "$line"
  fi
}

# ── Hero Banner (Sarina-inspired flowing script + Heatwave gradient) ──────────

supports_kitty_graphics() {
  [ "$USE_COLOR" -eq 1 ] || return 1
  [ "$TERM_COLS" -ge 48 ] || return 1
  # Never emit raw Kitty graphics inside tmux or GNU screen (swallowed/garbled by default)
  [ -z "${TMUX:-}" ] && [ -z "${STY:-}" ] || return 1
  if [ -n "${REX_SESSION:-}" ] || [ -n "${REX_BLOCK:-}" ] || [ -n "${REX_SERVER:-}" ] \
    || [ -n "${GHOSTTY_RESOURCES_DIR:-}" ] || [ -n "${KITTY_WINDOW_ID:-}" ]; then
    return 0
  fi
  case "${TERM_PROGRAM:-}:${TERM:-}" in
    *[Rr]ex*|*[Gg]hostty*|*[Kk]itty*|*WezTerm*) return 0 ;;
  esac
  return 1
}

print_kitty_logo() {
  printf "  "
  printf '\033_Gf=100,a=T,q=2,r=7,c=44,m=1;%s\033\\' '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'
  printf '\033_Gm=1;%s\033\\' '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'
  printf '\033_Gm=1;%s\033\\' 'j/V/Tsww2wIjlZ/YMF/Ej04rKD/Qe2KGeY6VbL19mI7xDSB+WoHxUqAPmphhngSMUX7Sqd5elUejETorUSDybWnJdwjVO6wDYAcwY1pBcBLBHyHjOsrPSqCHi8baEp3oO+g1NSdmmKdaVr4khxPLPwLcOa0gsCuI8k6STUP80tZlppvZ1inrfwOVW6HTOnVVKmyyVVTkMvmYZKabnZViJXB6GI7tZyAb8EwvDMy0mplu1gBilSIXSVR9LG44XkWDY8g2Cl0hI1EpukZgIvzKnsYfBsZMLzTeC/bDM9PNhkqxFXdm27krM93MmV5o5ARprDWAoUrH2jfA+auHHtMLA0/AfswL0wlp5g+EPlVbpPMb0DC/6P8naZ+QZkZZGYGmhGl4x9NAbH6REXCqvQlpZld0coHzZcpwvPR9V+UXHbs23t/k2gIYbP2dLeLjENA3v8h4wI6HT0gz26CTB7jd4S4tv8iYFcA4o4DeQC5wXogOHgPzi4w/bK2IPn6sebiaf1E6wZYZs4xuR5H9ycAyF7iFU0VX8klA0YxZgbmSjx9rXo1OLnCVTJUKsx/wAgtnzPprzOn4sWaUdYLpbP21F3H9Hx8CXWbMqniQeSXn8i3ABsInqUUxkFaZNTx+rFnTUo4ZQLsQ9XsBMDLQvadCSjIj1fwFubC3m+4FxX+NtcpINZsD9xK6cl0EWJvtroJi44VAHpKRap5vnRy7yhQhUOe3z9BpuBoDFxKeZnu7WQ4kFRQb39vx8IxUMx5df7FmmMnlRWBYQbHx9nHG1xgYCCQAZ4Wwv/kFxUZmsB9azp2k+lmUpO1f/H9xCEhP+e46pdQ9uCfpemV4Bbiz0FO3ysWP01O+OxPIUUoNpXqHGwSLC6w/gWPmCB5W6Km7zY6Hp6d8Fw0UKKXSwlQ+VwBvpqd8tw1Yi/by3YuOIjgbfY99m1LqRkJrdfQDiYWeunPtePixlSTqW8Cgel/grwX62vT81TM99f7PZj4uZf9IhfISnuEMW4B+Mz31quRFNi5l/6nAOIUag64oTxgXg24sCj4sWAskzvTU22/Hw8el7D9JoVYB3cJcTlHotHldXNq/X629x7Y8s+UpyS8g5GEgoRR8DHCOjW0sBUhL+fYEoESh4sNUViVASpGnfqXvANJSvj0RGKFQWWF6euaIFIolQBa6crsoyYqtsQ9w/l70LSC5yFP/SbsaSEv5tpFCbQM6ymu2lW+BrkWe+s/Z2Ug5NnL/R4R/XlCqaILpWuRp+EJayr6XbGrjxSJPwzfSUvbVB/9G4JowlVVWkafh1MpvIvuigD7gn2rzhwgOmZnjizwNX7PG9j1yTXE8/kQ7eNwHJKM9uE92wPM3F1hd5Gnot09B7msH/vsI7d1cdeA9oHORp+HndjdU3knypWoo+JeBHrM8jb4cm7K3qULZ9SVYNjZl7yUKtQX31bWkgqbolFmeRr7K/nBsyt4bFaqQ8K97aaJDdBbM8jTyH7FuduN8TFi4zZ2hszyNtlr/ffbYlL2b0PG0/Ql+sPkLaE/NjbM8jQ7bObCxKXtvU6j1SJILu3kY6DXL0+iQE42VpySfq2aCXwwkzPac+Zs1/q7YE5/4v3XnniU8798OA8Nme86sVND6mJSv2wMzFOrWCMjhuQjInO0587ujrJuPI6TwtV1zJ3a258wVR/6PszyNvgBix6R8PREYgb7/ujiA9fcpsAlYMdtz5jtODGxMytejFMqHmNrtZg6QOttz5p84eCl7TFJT9rxH5HvH/QYkFXsaL/jb2J8EWypKHAJOc2hcY61Np20Qnzmg2NP4nor+IDVlTwsgzzolRIX5XHkRSCj2NH61nPGmATNlL+No8bP9Kjp3UlP2NERnELoQHZDeEl2e62R0kpNa6NCWA+hUfB8ALwFPF3saf+jUoFJT9kQDRUCqvGLsvsMeUexpvNzphssvuozaiA4MJ4IDiPt4PE3eOPJ/TEn56iyFutamNk9zKPNKL4+nyespKV+9ATxO4GYsE+jq8TR5piL/OCXlq7rARIVKcDhfIzY5CIwHlno8TdRx1swzsp/9Pw4CPTyeJo9X9AfFnsb70B6oriUl5auTFWq1iz0/I4Uvge4eT5NXQtH48ZTkUiCTyMy8swwY7fU0/eko4+4Xxqee9cAwr6fp9wAeT5MdySm7hwB3BzCmD4A7vZ6mx81GkpyyuzaQqlAZDn0QYLN5cB6Q5fU0PUiFLtzUy2jnr4aytwE6mUEnr6fpB5E0qOSU3Y0tD1YxrdvL40Afr6fpt4QwBqZcklJ2bQc6RZDQDwCjfJ5ma8sZ81uELq0SgZhXfZ5mpccYUxxQWoVT3VpgmM/T7McKzJWrgVVAiwiYJ48AaT5Ps7cq+8OklF3z0Gbu6s5DQH+fp9l3kTSopJRdF6MTgTSVV2zrB2oekOfzNPMT4kDR40yInVeiMy1EAvfpDb/51+WMty3wdpiN61Ogp8/T/PXjvMvLgBVULFG4CYzzeZovqdjGsfN2dFKBcDetvgGk+zzNH6n6JrqzA/Aq1btAcR4wxedp7ieiFOTOTtaHo1PFH+4F7qxm82cP0M/naf4ULsmmcFwSk7/YTHjn0TwEjCnxtlhSgbHOJrwu4TcAcSXeFt9X8F3W4L95Fi89yhz4BZ3LMrvE2+LbCj6zKfAu4ZO8+WjsRN+/313ibRFw8eLE5C+eB/5ZDRXkbmBIibfFY5E2sMTkLxLR4SQ1HEpbGVfibXFvYvIXjwA3VZP58wAwuKJ7D6G+k+S/9yxjgJuxP+DXDu4Bkud4zz5uTtHRyZ/XUqhBhI95NW2O9+w5lflRibfFYfR97LLRyZ83AK5E12c8He0l+Ogc79n7Kxf4piaEsYL8DpgOlM7xnv0bQQsGVHmW5YJqlupt5Bzv2QcjaVCjkz+vAcxWqCSciwMcMsd79tfWXJpaDZTkT8C4Od6z5+HCvHwVIiH5s0TAF0ZC/xxIKPWe80AlxtgffadGGJhXe5V6z3nNDZ1JSP7sW8IvrdwBYDbgLfWe84NNctlB9SjztRdILPWec0+kDSwh+bN/AGvQpcWc+PAdb81J9bd+PE34ZuY6Hs8Dg0q953zixs7VrPiXsX+O9TXjdnfnX9BxajPmelv+Urmvf3845E/dCAyd6215yA2dGZX8SWOFv16Ymd6LAY/dMlT4k9Cxe9ERnD1nEZA+19vyYKQNblTyJ00U/u04k1/2baD/XG/Lt48xlzKBSAsv+h2dknDGXG/Lw7g4w3uFGZn88anWom/t0gW7Ghg/z9tqd2V/PDL54wvR92punlBp87ytStzUqZHJH5+PrlsYDsrRB8ye52110EH5zLHufyONV4Gked5WEZmZa2Tyx5egPVgbO7Bv+YCMed5Wvx2nT1uIHCeeHcDwed5W77m9o5UqAjrP2+r7kckf3Qo8jbtyjj6hleN5AeSbVSm4O9as1zzveS70mFQHw8BTzguUzfOe930I5JOBLhTQksgpADARWDrPe15Eea7+Vxl99B9Qa7DfB+NrIGae97yHKjiXxqPD8WqGsXi/t0zKZfO85ynCpFZYpRmR/GFL4FGgOaG3ZWeVeVsH5Ek3IvnD+sAu3Fm9YSMwtMzb+pBbJ9GI5A93A01wXzalmcDKMm/r30Msn8utD8taYby5/Qh4gJll3tbfE6GMSP5wCNqEXMOB0I64Mm/r/ZXs3+wwToG3CUgs87beE06drtIXSZm39SfxyR9cgY6LC4Wb+3PAtPne8+8PkidiggsV5O/AuPne833uv5hSy9GZmdxgcn8UnQR523zv+a74Ui3ztn4pPvmDeLRXMWF4b1RmrbdviGDikz+IVahFNmfb+hkYM997/vwqrrVJaL+Qcwmv2OOx873nP06YVp2uMsOT368F5AMpDqRxU8D9QMEC7wVBu8Aenvx+besUWR93eeb2WuC94JVwmETDk98/zVoILQidp+oyYN4C7wUfu1hO+WhTE2GSUHoRULjAe8GXRDjDk9+/Hh16cQL23uP2W+C94KMg9PUx3O8QtgddiHzZAu8FYWuaD4piG5b87vXW13sbG/r4Azoso3Sht01QHWuGJb97GrAA6OWid7IZiF3obRNW3oLDkt9t'
  printf '\033_Gm=0;%s\033\\' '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'
  printf "\n"
}

print_banner() {
  local platform="${OS_NAME} · ${ARCH_NAME}"
  print_line '\n'
  print_line '  %s·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·%s\n' "$LINE" "$RST"
  print_line '\n'
  if supports_kitty_graphics; then
    print_kitty_logo
  elif [ "$TERM_COLS" -ge 78 ]; then
    print_line '  %s⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣤⣤%s\n' "$HW1" "$RST"
    print_line '  %s⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣀⣴⣿⣿⡿⠋%s\n' "$HW1" "$RST"
    print_line '  %s⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢠⣾⣿⣿⣿⠟⠁%s\n' "$HW1" "$RST"
    print_line '  %s⠀⠀⠀⠀⠀⠀⣀⣠⣤⣴⣶⣶⣶⡶⠀⠀⠀⠀⠀⠀⠀⢀⣴⣿⣿⣿⡿⠁⣀⣀⣤⣤⣶⣶⣶⣄⠀⠀⠀⢀⣀⣠⣤⣤⣶⣶⣶⣤⣄⠀⠀⠀⠀⠀⠀⣠⣴⣶⣿⣦⡀⠀⣀⣴⣾⣿⣿⣷⡄%s\n' "$HW2" "$RST"
    print_line '  %s⠀⠀⣀⣴⣶⣿⣿⣿⡿⠟⠋⢉⣠⣶⣶⣦⠀⠀⠀⠀⣠⣾⣿⣿⣿⣿⣶⣿⣿⡿⠿⢿⣿⣿⣿⣿⣧⣴⣾⣿⣿⡿⠟⠛⣹⣿⣿⣿⣿⠀⠀⢀⣠⣴⣿⣿⣿⣿⣿⣿⣿⣾⣿⣿⣿⠿⠋⠁⠀⢀⣠⣴⣦%s\n' "$HW2" "$RST"
    print_line '  %s⠀⣾⣿⣿⣿⣿⣋⣁⣤⣴⣾⣿⣿⣿⣿⡿⢀⣠⣴⣿⣿⣿⣿⣿⡿⠟⠋⢉⣠⣴⣶⣿⣿⣿⣿⣿⣿⣿⣿⡟⠁⢀⣀⣤⣿⣿⣿⣿⣿⣿⣿⣿⡿⠿⠋⠉⢈⣿⣿⣿⣿⣿⣟⠋⠀⠀⣀⣤⣶⣿⣿⠟⠁%s\n' "$HW3" "$RST"
    print_line '  %s⠀⢻⣿⣿⣿⣿⣿⣿⣿⠿⠛⣽⣿⣿⣿⣷⣿⣿⠿⠻⠿⠿⠟⢁⣤⣶⣾⣿⣿⣿⣿⡿⠟⠋⠹⣿⣿⣿⣿⣿⣿⣿⣿⣿⡿⠟⠉⠛⠛⠛⠋⠉⠀⢀⣤⣾⣿⣿⢿⣿⣿⣿⣿⣿⣿⣿⣿⣿⠿⠋⠁%s\n' "$HW3" "$RST"
    print_line '  %s⠀⠀⠉⠛⠛⠛⠛⠉⢀⣠⣼⣿⣿⣿⡿⠟⠋⠀⠀⠀⠀⠀⠀⠈⠛⠛⠛⠛⠋⠉⠀⠀⠀⠀⠀⠙⠻⠿⠿⠿⠿⠛⠋⠁⠀⠀⠀⠀⠀⠀⠀⠀⢾⣿⡿⠟⠉⠀⠀⠙⠿⠿⠿⠿⠟⠛⠉%s\n' "$HW4" "$RST"
    print_line '  %s⠀⠀⠀⠀⠀⢀⣤⣾⣿⣿⣿⣿⠟⠉%s\n' "$HW4" "$RST"
    print_line '  %s⠀⠀⠀⠀⣴⣿⣿⣿⣿⣿⠟⠁%s\n' "$HW5" "$RST"
    print_line '  %s⠀⠀⠀⠀⠛⠻⠛⠛⠉%s\n' "$HW5" "$RST"
  elif [ "$TERM_COLS" -ge 58 ]; then
    print_line '  %s⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⢀⣤⣶⡆%s\n' "$HW1" "$RST"
    print_line '  %s⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⠀⣠⣾⣿⡿⠋%s\n' "$HW1" "$RST"
    print_line '  %s⠀⠀⠀⠀⣀⣠⣤⣴⣶⡶⠆⠀⠀⠀⠀⠀⢠⣾⣿⣿⠟⣁⣠⣤⣤⣶⣤⡀⠀⢀⣀⣤⣤⣶⣶⣶⣤⡀⠀⠀⠀⣀⣤⣶⣶⣄⢀⣠⣴⣿⣿⡦%s\n' "$HW2" "$RST"
    print_line '  %s⠀⣤⣾⣿⣿⠿⠋⣉⣤⣶⣿⣷⠀⢀⣠⣴⣿⣿⣿⣿⡿⠿⠛⣛⣿⣿⣿⣿⣾⣿⡿⠛⠉⣱⣿⣿⣿⣧⣤⣴⣾⡿⠿⢿⣿⣿⣿⣿⠿⠋⠁⢀⣠⣶⡾⠂%s\n' "$HW3" "$RST"
    print_line '  %s⠸⣿⣿⣿⣿⣾⣿⠿⢻⣿⣿⣯⣶⣿⠿⣿⣿⠟⣋⣥⣴⣾⣿⣿⡿⠟⢿⣿⣿⣿⣶⣶⣿⣿⡿⠛⠿⠿⠟⠋⢁⣠⣶⣿⣿⣿⣿⣷⣦⣶⣾⣿⠟⠋%s\n' "$HW3" "$RST"
    print_line '  %s⠀⠈⠙⠛⠛⠉⣠⣴⣿⣿⡿⠟⠉⠀⠀⠀⠀⠀⠛⠛⠛⠛⠉⠁⠀⠀⠀⠙⠻⠿⠛⠛⠉⠁⠀⠀⠀⠀⠀⠰⠿⠟⠋⠁⠈⠛⠿⠿⠛⠛⠉%s\n' "$HW4" "$RST"
    print_line '  %s⠀⠀⠀⢀⣴⣿⣿⣿⠟⠁%s\n' "$HW5" "$RST"
    print_line '  %s⠀⠀⠀⠻⠿⠿⠛⠁%s\n' "$HW5" "$RST"
  else
    print_line '  %s%sgbox%s\n' "$BOLD" "$HW2" "$RST"
  fi
  print_line '\n'
  print_line '  %s%sMeet gbox.%s  %sEphemeral GPUs over SSH and Rex.%s\n' "$BOLD" "$INK" "$RST" "$MUTED" "$RST"
  print_line '  %s%s%s  %s·%s  %sUses your Colab & Kaggle GPUs%s\n' "$HW2" "$platform" "$RST" "$LINE" "$RST" "$MUTED" "$RST"
  if [ "$DRY_RUN" -eq 1 ]; then
    print_line '\n  %s DRY-RUN %s %sInspection only — no changes will be made%s\n' \
      "$PILL" "$RST" "$MUTED" "$RST"
  elif [ "$DEMO" -eq 1 ]; then
    print_line '\n  %s DEMO %s %sSandboxed preview — no changes will be made%s\n' \
      "$PILL_VIOLET" "$RST" "$MUTED" "$RST"
  fi
  print_line '\n  %s·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·  ·%s\n\n' "$LINE" "$RST"
}

# ── System State Model (8 top-level nodes + demo-only acquisition node) ───────
# Indices: 0=uv, 1=ssh, 2=cloudflared, 3=gbox, 4=colab, 5=kaggle, 6=rex, 7=tailscale, 8=acquisition (demo only)

NODE_NAMES=("uv" "SSH key" "cloudflared" "gbox" "Colab CLI" "Kaggle CLI" "Rex CLI" "Tailscale" "Acquisition")
NODE_EXPANDED=(0 0 0 0 0 0 0 0 0)

HAS_UV=0;          UV_VER=""
HAS_PATH=0
HAS_SSH_KEY=0;     SSH_KEY_PATH=""
HAS_CF=0;          CF_VER=""
HAS_GBOX=0;        GBOX_VER=""
HAS_COLAB=0;       COLAB_VER="";      HAS_COLAB_AUTH=0
HAS_KAGGLE=0;      KAGGLE_VER="";     HAS_KAGGLE_AUTH=0
HAS_REX=0;         REX_INFO="";       REX_NEEDS_LINK=0
HAS_TS=0;          HAS_TS_KEY=0
AUTO_GBOX_TRIED=0

detect_shell_rc() {
  local sh_name
  sh_name=$(basename "${SHELL:-zsh}")
  case "$sh_name" in
    zsh)  echo "$HOME/.zshrc" ;;
    bash) echo "$HOME/.bashrc" ;;
    fish) echo "$HOME/.config/fish/config.fish" ;;
    *)    echo "$HOME/.profile" ;;
  esac
}

detect_system() {
  if [ "$DEMO" -eq 1 ]; then
    HAS_UV=0;          UV_VER=""; HAS_PATH=0
    HAS_SSH_KEY=0;     SSH_KEY_PATH=""
    HAS_CF=0;          CF_VER=""
    HAS_GBOX=0;        GBOX_VER=""
    HAS_COLAB=1;       COLAB_VER="0.7.5"; HAS_COLAB_AUTH=0
    HAS_KAGGLE=0;      KAGGLE_VER="";     HAS_KAGGLE_AUTH=0
    HAS_REX=1;         REX_INFO="Rex.app found (not symlinked)"; REX_NEEDS_LINK=1
    HAS_TS=0;          HAS_TS_KEY=0
    return 0
  fi

  HAS_UV=0; UV_VER=""
  if command -v uv >/dev/null 2>&1; then
    HAS_UV=1
    UV_VER=$(uv --version 2>/dev/null | head -n 1 | awk '{print $1, $2}' || echo "installed")
  fi

  local rc_file
  rc_file=$(detect_shell_rc)
  HAS_PATH=0
  if [ -f "$rc_file" ] && grep -Fq '.local/bin' "$rc_file" 2>/dev/null; then
    HAS_PATH=1
  fi

  HAS_SSH_KEY=0; SSH_KEY_PATH=""
  for key in "$HOME/.ssh/id_ed25519" "$HOME/.ssh/id_ecdsa" "$HOME/.ssh/id_rsa"; do
    if [ -f "$key" ] && [ -f "${key}.pub" ]; then
      HAS_SSH_KEY=1
      SSH_KEY_PATH="$key"
      break
    fi
  done

  HAS_CF=0; CF_VER=""
  if command -v cloudflared >/dev/null 2>&1; then
    HAS_CF=1
    CF_VER=$(cloudflared --version 2>/dev/null | head -n 1 | awk '{print $3}' || echo "installed")
  fi

  HAS_GBOX=0; GBOX_VER=""
  if command -v gbox >/dev/null 2>&1; then
    HAS_GBOX=1
    GBOX_VER=$(gbox version 2>/dev/null | head -n 1 || echo "installed")
  fi

  HAS_COLAB=0; COLAB_VER=""; HAS_COLAB_AUTH=0
  if command -v colab >/dev/null 2>&1; then
    HAS_COLAB=1
    COLAB_VER=$(colab version 2>/dev/null | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1 || echo "installed")
  fi
  if [ -f "$HOME/.config/colab-cli/token.json" ]; then
    HAS_COLAB_AUTH=1
  elif [ "$OS_NAME" = "macOS" ] && command -v security >/dev/null 2>&1 \
    && security dump-keychain 2>/dev/null | grep -qi 'colab'; then
    HAS_COLAB_AUTH=1
  elif [ -f "$HOME/.config/colab-cli/colab.log" ] \
    && grep -q 'colab.research.google.com' "$HOME/.config/colab-cli/colab.log" 2>/dev/null; then
    HAS_COLAB_AUTH=1
  fi

  HAS_KAGGLE=0; KAGGLE_VER=""; HAS_KAGGLE_AUTH=0
  if command -v kaggle >/dev/null 2>&1; then
    HAS_KAGGLE=1
    KAGGLE_VER=$(kaggle --version 2>/dev/null | head -n 1 || echo "installed")
  fi
  if [ -f "$HOME/.kaggle/credentials.json" ] || [ -f "$HOME/.kaggle/kaggle.json" ]; then
    HAS_KAGGLE_AUTH=1
  fi

  HAS_REX=0; REX_INFO=""; REX_NEEDS_LINK=0
  if command -v rex >/dev/null 2>&1; then
    HAS_REX=1
    REX_INFO=$(rex version 2>/dev/null | head -n 1 || echo "installed")
  elif [ -x "$REX_APP_BIN" ]; then
    HAS_REX=1
    REX_NEEDS_LINK=1
    REX_INFO="Rex.app found (not symlinked)"
  fi

  HAS_TS=0; HAS_TS_KEY=0
  if command -v tailscale >/dev/null 2>&1 || [ -d "/Applications/Tailscale.app" ]; then
    HAS_TS=1
  fi
  if [ -f "$HOME/.config/gbox/config.json" ] \
    && grep -q '"tailscale_auth_key": "tskey-' "$HOME/.config/gbox/config.json" 2>/dev/null; then
    HAS_TS_KEY=1
  fi
}

NODE_ST=""
NODE_DETAIL=""

get_node_status() {
  local idx="$1"
  case "$idx" in
    0)
      if [ "$HAS_UV" -eq 1 ]; then
        if [ "$HAS_PATH" -eq 1 ]; then
          NODE_ST="ok"; NODE_DETAIL="$UV_VER"
        else
          NODE_ST="warn"; NODE_DETAIL="$UV_VER · add ~/.local/bin to PATH"
        fi
      else
        NODE_ST="missing"; NODE_DETAIL="not installed (required)"
      fi
      ;;
    1)
      if [ "$HAS_SSH_KEY" -eq 1 ]; then
        NODE_ST="ok"; NODE_DETAIL="$SSH_KEY_PATH"
      else
        NODE_ST="missing"; NODE_DETAIL="no key in ~/.ssh"
      fi
      ;;
    2)
      if [ "$HAS_CF" -eq 1 ]; then
        NODE_ST="ok"; NODE_DETAIL="v$CF_VER · zero-secret tunnels"
      else
        NODE_ST="missing"; NODE_DETAIL="not installed (recommended)"
      fi
      ;;
    3)
      if [ "$HAS_GBOX" -eq 1 ]; then
        NODE_ST="ok"; NODE_DETAIL="$GBOX_VER"
      else
        NODE_ST="missing"; NODE_DETAIL="not installed"
      fi
      ;;
    4)
      if [ "$HAS_COLAB" -eq 1 ]; then
        if [ "$HAS_COLAB_AUTH" -eq 1 ]; then
          NODE_ST="ok"; NODE_DETAIL="v$COLAB_VER · authenticated"
        else
          NODE_ST="warn"; NODE_DETAIL="v$COLAB_VER · not signed in"
        fi
      else
        NODE_ST="missing"; NODE_DETAIL="not installed (optional)"
      fi
      ;;
    5)
      if [ "$HAS_KAGGLE" -eq 1 ]; then
        if [ "$HAS_KAGGLE_AUTH" -eq 1 ]; then
          NODE_ST="ok"; NODE_DETAIL="$KAGGLE_VER · authenticated"
        else
          NODE_ST="warn"; NODE_DETAIL="$KAGGLE_VER · not signed in"
        fi
      else
        NODE_ST="missing"; NODE_DETAIL="not installed (optional)"
      fi
      ;;
    6)
      if [ "$HAS_REX" -eq 1 ]; then
        if [ "$REX_NEEDS_LINK" -eq 1 ]; then
          NODE_ST="warn"; NODE_DETAIL="$REX_INFO"
        else
          NODE_ST="ok"; NODE_DETAIL="$REX_INFO"
        fi
      else
        NODE_ST="missing"; NODE_DETAIL="optional · superlogical.com"
      fi
      ;;
    7)
      if [ "$HAS_TS_KEY" -eq 1 ]; then
        NODE_ST="ok"; NODE_DETAIL="auth key configured"
      elif [ "$HAS_TS" -eq 1 ]; then
        NODE_ST="ok"; NODE_DETAIL="installed · using cloudflared"
      else
        NODE_ST="missing"; NODE_DETAIL="optional (cloudflared works without it)"
      fi
      ;;
    8)
      NODE_ST="info"; NODE_DETAIL="mocked previews · no changes"
      ;;
  esac
}

PRIMARY_ACT=""
PRIMARY_HINT=""

get_primary_action() {
  local idx="$1"
  PRIMARY_ACT=""
  PRIMARY_HINT=""
  case "$idx" in
    0)
      if [ "$HAS_UV" -eq 0 ]; then
        PRIMARY_ACT="uv_install"; PRIMARY_HINT="enter install"
      elif [ "$HAS_PATH" -eq 0 ]; then
        PRIMARY_ACT="uv_path"; PRIMARY_HINT="enter add PATH"
      else
        PRIMARY_HINT="→ options"
      fi
      ;;
    1)
      if [ "$HAS_SSH_KEY" -eq 0 ]; then
        PRIMARY_ACT="ssh_gen"; PRIMARY_HINT="enter generate"
      fi
      ;;
    2)
      if [ "$HAS_CF" -eq 0 ]; then
        PRIMARY_ACT="cf_install"; PRIMARY_HINT="enter install"
      else
        PRIMARY_HINT="→ update"
      fi
      ;;
    3)
      if [ "$HAS_GBOX" -eq 0 ]; then
        PRIMARY_ACT="gbox_install"; PRIMARY_HINT="enter install"
      else
        PRIMARY_HINT="→ options"
      fi
      ;;
    4)
      if [ "$HAS_COLAB" -eq 0 ]; then
        PRIMARY_ACT="colab_install"; PRIMARY_HINT="enter install"
      elif [ "$HAS_COLAB_AUTH" -eq 0 ]; then
        PRIMARY_ACT="colab_auth"; PRIMARY_HINT="enter sign in"
      else
        PRIMARY_HINT="→ options"
      fi
      ;;
    5)
      if [ "$HAS_KAGGLE" -eq 0 ]; then
        PRIMARY_ACT="kaggle_install"; PRIMARY_HINT="enter install"
      elif [ "$HAS_KAGGLE_AUTH" -eq 0 ]; then
        PRIMARY_ACT="kaggle_auth"; PRIMARY_HINT="enter sign in"
      else
        PRIMARY_HINT="→ options"
      fi
      ;;
    6)
      if [ "$REX_NEEDS_LINK" -eq 1 ]; then
        PRIMARY_ACT="rex_link"; PRIMARY_HINT="enter link"
      elif [ "$HAS_REX" -eq 0 ]; then
        PRIMARY_ACT="rex_info"; PRIMARY_HINT="enter info"
      fi
      ;;
    7)
      if [ "$HAS_TS_KEY" -eq 0 ]; then
        PRIMARY_ACT="ts_set"; PRIMARY_HINT="enter set key"
      else
        PRIMARY_HINT="→ options"
      fi
      ;;
    8)
      PRIMARY_ACT="acq_kaggle_ok"; PRIMARY_HINT="enter preview"
      ;;
  esac
}

NEXT_REQ_ACT=""
NEXT_REQ_LABEL=""

get_next_required_step() {
  NEXT_REQ_ACT=""
  NEXT_REQ_LABEL=""
  if [ "$HAS_UV" -eq 0 ]; then
    NEXT_REQ_ACT="uv_install"; NEXT_REQ_LABEL="Install uv"
  elif [ "$HAS_PATH" -eq 0 ]; then
    NEXT_REQ_ACT="uv_path"; NEXT_REQ_LABEL="Add ~/.local/bin to PATH"
  elif [ "$HAS_SSH_KEY" -eq 0 ]; then
    NEXT_REQ_ACT="ssh_gen"; NEXT_REQ_LABEL="Generate SSH key"
  elif [ "$HAS_CF" -eq 0 ] && [ "$HAS_TS_KEY" -eq 0 ]; then
    NEXT_REQ_ACT="cf_install"; NEXT_REQ_LABEL="Install cloudflared"
  elif [ "$HAS_GBOX" -eq 0 ] && [ "$AUTO_GBOX_TRIED" -eq 0 ]; then
    NEXT_REQ_ACT="gbox_install"; NEXT_REQ_LABEL="Install gbox"
  fi
}

action_to_node() {
  case "$1" in
    uv_install|uv_path) echo 0 ;;
    ssh_gen) echo 1 ;;
    cf_install) echo 2 ;;
    gbox_install|gbox_doctor) echo 3 ;;
    colab_install|colab_auth) echo 4 ;;
    kaggle_install|kaggle_auth) echo 5 ;;
    rex_link|rex_info) echo 6 ;;
    ts_set|ts_clear) echo 7 ;;
    acq_kaggle_ok|acq_kaggle_timeout|acq_colab_ok) echo 8 ;;
    *) echo -1 ;;
  esac
}

# Build visible rows for the tree TUI:
# ROW_KIND: "node" | "action" | "finish"
# ROW_NODE: 0..8 (or -1 for finish)
# ROW_ACTION: action ID string
# ROW_LABEL: display text
# ROW_STATE: ok|todo|info
# ROW_IS_LAST: 1 if last child under parent

ROW_KIND=()
ROW_NODE=()
ROW_ACTION=()
ROW_LABEL=()
ROW_STATE=()
ROW_IS_LAST=()

add_action_row() {
  ROW_KIND+=("action")
  ROW_NODE+=("$1")
  ROW_ACTION+=("$2")
  ROW_LABEL+=("$3")
  ROW_STATE+=("$4")
  ROW_IS_LAST+=("$5")
}

rebuild_rows() {
  ROW_KIND=()
  ROW_NODE=()
  ROW_ACTION=()
  ROW_LABEL=()
  ROW_STATE=()
  ROW_IS_LAST=()

  local n=0
  while [ "$n" -lt "${#NODE_NAMES[@]}" ]; do
    if [ "$n" -eq 8 ] && [ "$DEMO" -eq 0 ]; then
      n=$((n + 1))
      continue
    fi
    if [ "$n" -eq 3 ] && [ "$AUTO_GBOX_TRIED" -eq 1 ]; then
      n=$((n + 1))
      continue
    fi
    ROW_KIND+=("node")
    ROW_NODE+=("$n")
    ROW_ACTION+=("")
    ROW_LABEL+=("${NODE_NAMES[$n]}")
    ROW_STATE+=("")
    ROW_IS_LAST+=(0)

    if [ "${NODE_EXPANDED[$n]}" -eq 1 ]; then
      case "$n" in
        0) # uv
          if [ "$HAS_UV" -eq 1 ]; then
            add_action_row 0 "uv_install" "Reinstall / update uv" "ok" 0
          else
            add_action_row 0 "uv_install" "Install uv (astral.sh/uv)" "todo" 0
          fi
          local rc_short
          rc_short=$(detect_shell_rc)
          rc_short="${rc_short#"$HOME"/}"
          if [ "$HAS_PATH" -eq 1 ]; then
            add_action_row 0 "uv_path" "~/.local/bin already in ~/$rc_short" "ok" 1
          else
            add_action_row 0 "uv_path" "Add ~/.local/bin to ~/$rc_short" "todo" 1
          fi
          ;;
        1) # SSH key
          if [ "$HAS_SSH_KEY" -eq 1 ]; then
            add_action_row 1 "ssh_gen" "SSH key ready ($SSH_KEY_PATH)" "ok" 1
          else
            add_action_row 1 "ssh_gen" "Generate ~/.ssh/id_ed25519 keypair" "todo" 1
          fi
          ;;
        2) # cloudflared
          if [ "$HAS_CF" -eq 1 ]; then
            add_action_row 2 "cf_install" "Update cloudflared" "ok" 1
          else
            add_action_row 2 "cf_install" "Install cloudflared (zero-secret SSH tunnels)" "todo" 1
          fi
          ;;
        3) # gbox
          if [ "$HAS_GBOX" -eq 1 ]; then
            add_action_row 3 "gbox_install" "Update gbox to latest" "ok" 0
          else
            add_action_row 3 "gbox_install" "Install gbox CLI via uv" "todo" 0
          fi
          add_action_row 3 "gbox_doctor" "Run gbox doctor check" "info" 1
          ;;
        4) # Colab CLI
          if [ "$HAS_COLAB" -eq 1 ]; then
            add_action_row 4 "colab_install" "Update google-colab-cli to latest" "ok" 0
          else
            add_action_row 4 "colab_install" "Install google-colab-cli" "todo" 0
          fi
          if [ "$HAS_COLAB_AUTH" -eq 1 ]; then
            add_action_row 4 "colab_auth" "Re-authenticate Google Colab (OAuth)" "ok" 1
          else
            add_action_row 4 "colab_auth" "Sign in to Google Colab (opens browser)" "todo" 1
          fi
          ;;
        5) # Kaggle CLI
          if [ "$HAS_KAGGLE" -eq 1 ]; then
            add_action_row 5 "kaggle_install" "Update kaggle CLI to latest" "ok" 0
          else
            add_action_row 5 "kaggle_install" "Install kaggle CLI" "todo" 0
          fi
          if [ "$HAS_KAGGLE_AUTH" -eq 1 ]; then
            add_action_row 5 "kaggle_auth" "Re-authenticate Kaggle" "ok" 1
          else
            add_action_row 5 "kaggle_auth" "Sign in to Kaggle (kaggle auth login)" "todo" 1
          fi
          ;;
        6) # Rex CLI
          if [ "$REX_NEEDS_LINK" -eq 1 ]; then
            add_action_row 6 "rex_link" "Symlink Rex.app CLI → ~/.local/bin/rex" "todo" 1
          elif [ "$HAS_REX" -eq 1 ]; then
            add_action_row 6 "rex_link" "Rex CLI linked & ready ($REX_INFO)" "ok" 1
          else
            add_action_row 6 "rex_info" "Install Rex.app from superlogical.com (optional)" "info" 1
          fi
          ;;
        7) # Tailscale
          if [ "$HAS_TS_KEY" -eq 1 ]; then
            add_action_row 7 "ts_set" "Update Tailscale auth key (hidden input)" "ok" 0
            add_action_row 7 "ts_clear" "Clear Tailscale auth key (use cloudflared)" "info" 1
          else
            add_action_row 7 "ts_set" "Set optional Tailscale auth key (hidden input)" "todo" 1
          fi
          ;;
        8) # Acquisition (demo sandbox only)
          add_action_row 8 "acq_kaggle_ok" "Preview: gbox kaggle spawn (queued, then ready)" "info" 0
          add_action_row 8 "acq_kaggle_timeout" "Preview: gbox kaggle spawn (timeout failure)" "info" 0
          add_action_row 8 "acq_colab_ok" "Preview: gbox colab spawn (tunnel fallback)" "info" 1
          ;;
      esac
    fi
    n=$((n + 1))
  done

  ROW_KIND+=("finish")
  ROW_NODE+=(-1)
  ROW_ACTION+=("finish")
  ROW_LABEL+=("Finish setup")
  ROW_STATE+=("")
  ROW_IS_LAST+=(0)
  if [ "$CURSOR" -ge "${#ROW_KIND[@]}" ]; then
    CURSOR=$(( ${#ROW_KIND[@]} - 1 ))
  fi
}

# ── Live Tree Renderer (Single Persistent In-Place View) ──────────────────────

LAST_DRAWN_LINES=0
STATUS_LINE=""
CURSOR=0

clear_tree_area() {
  if [ "$LAST_DRAWN_LINES" -gt 0 ]; then
    printf '\033[%dA\r\033[J' "$LAST_DRAWN_LINES"
    LAST_DRAWN_LINES=0
  fi
}

render_tree() {
  local spin_action="${1:-}"
  local spin_frame="${2:-}"
  local spin_node=-1
  if [ -n "$spin_action" ]; then
    spin_node=$(action_to_node "$spin_action")
  fi

  local prefix=""
  if [ "$LIVE" -eq 1 ]; then
    if [ "$REDRAW" -eq 1 ]; then
      REDRAW=0
      read_terminal_size
      LAST_DRAWN_LINES=0
      prefix=$'\033[2J\033[H'
    elif [ "$LAST_DRAWN_LINES" -gt 0 ]; then
      printf -v prefix '\033[%dA\r' "$LAST_DRAWN_LINES"
    fi
  fi

  FRAME_BUF=""
  FRAME_LINES=0

  buf_line '  %s◆%s %s%sSetup%s   %s↑/↓ move · enter run · → options · a all · q done%s\n' \
    "$HW3" "$RST" "$BOLD" "$INK" "$RST" "$MUTED" "$RST"
  buf_line '  %s──────────────────────────────────────────────────────────────────────────%s\n' "$LINE" "$RST"

  local count=${#ROW_KIND[@]}
  local i=0 end=$count
  if [ "$LIVE" -eq 1 ]; then
    local visible=$((TERM_ROWS - 6))
    [ "$visible" -gt 0 ] || visible=1
    if [ "$count" -gt "$visible" ]; then
      i=$((CURSOR - visible + 1))
      [ "$i" -ge 0 ] || i=0
      end=$((i + visible))
    fi
  fi

  while [ "$i" -lt "$end" ]; do
    local kind="${ROW_KIND[$i]}"
    local is_sel=0
    [ "$i" -eq "$CURSOR" ] && is_sel=1

    if [ "$kind" = "node" ]; then
      local nid="${ROW_NODE[$i]}"
      local exp="${NODE_EXPANDED[$nid]}"
      local chevron=" "
      if [ "$exp" -eq 1 ]; then
        chevron="▾"
      elif [ "$is_sel" -eq 1 ]; then
        chevron="▸"
      fi

      get_node_status "$nid"
      local st="$NODE_ST" detail="$NODE_DETAIL"

      local icon scolor
      if [ -n "$spin_frame" ] && [ "$nid" -eq "$spin_node" ] && [ "$exp" -eq 0 ]; then
        icon="$spin_frame"; scolor="$HW3"
      else
        case "$st" in
          ok)      icon="●"; scolor="$GREEN" ;;
          warn)    icon="◐"; scolor="$YELLOW" ;;
          update)  icon="↑"; scolor="$HW1" ;;
          *)       icon="○"; scolor="$MUTED" ;;
        esac
      fi

      if [ "$is_sel" -eq 1 ]; then
        get_primary_action "$nid"
        local hint_part=""
        if [ -n "$PRIMARY_HINT" ] && [ "$exp" -eq 0 ]; then
          hint_part="  ${LINE}· ${HW1}${PRIMARY_HINT}${RST}"
        fi
        buf_line '  %s❯%s %s%s%s %s%s%s %s%-15s%s %s%s%s%s\n' \
          "$HW1" "$RST" "$HW3" "$chevron" "$RST" "$scolor" "$icon" "$RST" \
          "$BOLD$INK" "${NODE_NAMES[$nid]}" "$RST" "$HW2" "$detail" "$RST" "$hint_part"
      else
        buf_line '    %s%s%s %s%s%s %s%-15s%s %s%s%s\n' \
          "$MUTED" "$chevron" "$RST" "$scolor" "$icon" "$RST" \
          "$INK" "${NODE_NAMES[$nid]}" "$RST" "$MUTED" "$detail" "$RST"
      fi

    elif [ "$kind" = "action" ]; then
      local act="${ROW_ACTION[$i]}"
      local lbl="${ROW_LABEL[$i]}"
      local ast="${ROW_STATE[$i]}"
      local branch="├─"
      [ "${ROW_IS_LAST[$i]}" -eq 1 ] && branch="└─"

      if [ "$TS_PROMPT" -eq 1 ] && [ "$act" = "ts_set" ]; then
        local box_w=42
        local max_box=$((TERM_COLS - 16))
        [ "$max_box" -lt 16 ] && max_box=16
        [ "$box_w" -gt "$max_box" ] && box_w=$max_box
        local rule="" r_i=0
        while [ "$r_i" -lt "$box_w" ]; do
          rule="${rule}─"
          r_i=$((r_i + 1))
        done
        local inner_w=$((box_w - 2))
        local inner=""
        if [ "$TS_INPUT_LEN" -eq 0 ]; then
          local ph="tskey-auth-..."
          local ph_len=${#ph}
          [ "$ph_len" -gt $((inner_w - 1)) ] && ph="${ph:0:$((inner_w - 1))}" && ph_len=${#ph}
          local pad_len=$((inner_w - ph_len - 1))
          [ "$pad_len" -lt 0 ] && pad_len=0
          local pad="" p_i=0
          while [ "$p_i" -lt "$pad_len" ]; do pad="${pad} "; p_i=$((p_i + 1)); done
          inner="${HW3}▎${RST}${MUTED}${ph}${pad}${RST}"
        else
          local show_dots=$TS_INPUT_LEN
          [ "$show_dots" -gt $((inner_w - 1)) ] && show_dots=$((inner_w - 1))
          local dots="" d_i=0
          while [ "$d_i" -lt "$show_dots" ]; do dots="${dots}•"; d_i=$((d_i + 1)); done
          local pad_len=$((inner_w - show_dots - 1))
          [ "$pad_len" -lt 0 ] && pad_len=0
          local pad="" p_i=0
          while [ "$p_i" -lt "$pad_len" ]; do pad="${pad} "; p_i=$((p_i + 1)); done
          inner="${INK}${dots}${HW3}▎${RST}${pad}"
        fi
        buf_line '      %s│%s  %s╭%s╮%s\n' "$LINE" "$RST" "$HW3" "$rule" "$RST"
        buf_line '      %s%s%s %s│%s %s %s│%s  %senter save · esc cancel%s\n' \
          "$LINE" "$branch" "$RST" "$HW3" "$RST" "$inner" "$HW3" "$RST" "$MUTED" "$RST"
        buf_line '         %s╰%s╯%s\n' "$HW3" "$rule" "$RST"
        i=$((i + 1))
        continue
      fi

      local aicon acolor
      if [ -n "$spin_action" ] && [ "$act" = "$spin_action" ]; then
        aicon="$spin_frame"; acolor="$HW3"
      else
        case "$ast" in
          ok)   aicon="✓"; acolor="$GREEN" ;;
          todo) aicon="○"; acolor="$HW1" ;;
          *)    aicon="·"; acolor="$MUTED" ;;
        esac
      fi

      if [ "$is_sel" -eq 1 ]; then
        buf_line '      %s%s%s %s❯%s %s%s%s %s%s%s\n' \
          "$LINE" "$branch" "$RST" "$HW1" "$RST" "$acolor" "$aicon" "$RST" "$BOLD$INK" "$lbl" "$RST"
      else
        buf_line '      %s%s%s   %s%s%s %s%s%s\n' \
          "$LINE" "$branch" "$RST" "$acolor" "$aicon" "$RST" "$MUTED" "$lbl" "$RST"
      fi

    elif [ "$kind" = "finish" ]; then
      buf_line '\n'
      get_next_required_step
      if [ -n "$NEXT_REQ_ACT" ]; then
        if [ "$is_sel" -eq 1 ]; then
          buf_line '  %s❯%s %s Next: %s %s   %sq quit%s\n' \
            "$HW1" "$RST" "$PILL_VIOLET" "$NEXT_REQ_LABEL" "$RST" "$MUTED" "$RST"
        else
          buf_line '    %s[ Next: %s ]%s\n' "$MUTED" "$NEXT_REQ_LABEL" "$RST"
        fi
      else
        if [ "$is_sel" -eq 1 ]; then
          buf_line '  %s❯%s %s Finish & Continue %s   %sor press q%s\n' \
            "$HW1" "$RST" "$PILL" "$RST" "$MUTED" "$RST"
        else
          buf_line '    %s[ Finish & Continue ]%s\n' "$MUTED" "$RST"
        fi
      fi
    fi

    i=$((i + 1))
  done

  buf_line '\n'
  if [ -n "$STATUS_LINE" ]; then
    buf_line '  %s\n' "$STATUS_LINE"
  else
    buf_line '  %sPress enter on any item to run it, → for options, or a to install all.%s\n' "$MUTED" "$RST"
  fi

  local suffix=""
  if [ "$LIVE" -eq 1 ]; then
    # Erase any leftover lines only when the new frame shrank (no pre-clear flash)
    if [ "$FRAME_LINES" -lt "$LAST_DRAWN_LINES" ]; then
      suffix=$'\033[J'
    fi
    printf '\033[?2026h%s%s%s\033[?2026l' "$prefix" "$FRAME_BUF" "$suffix"
    LAST_DRAWN_LINES=$FRAME_LINES
  else
    printf '%s' "$FRAME_BUF"
  fi
}

# ── Action Runner (In-Place Spinner Inside the Tree) ──────────────────────────

SPINNER_FRAMES=("⠋" "⠙" "⠹" "⠸" "⠼" "⠴" "⠦" "⠧" "⠇" "⠏")

action_error() {
  STATUS_LINE="${RED}✗${RST} ${INK}$*${RST}"
  return 1
}

run_action_cmd() {
  local action_id="$1" label="$2"
  shift 2

  if [ "$LIVE" -eq 0 ] && [ "$YES" -eq 1 ]; then
    print_line '  %s\n' "$label"
  fi

  if [ "$DEMO" -eq 0 ]; then
    if ! ACTIVE_LOG=$(mktemp "${TMPDIR:-/tmp}/gbox-act.XXXXXX" 2>/dev/null); then
      action_error "Cannot create an action log in ${TMPDIR:-/tmp}."
      return 1
    fi
    # Give the action its own process group so cleanup also reaches its children.
    set -m
    ACTIVE_GROUP=1
    "$@" </dev/null >"$ACTIVE_LOG" 2>&1 &
    ACTIVE_PID=$!
    set +m
  fi

  local f=0 ch
  while [ "$LIVE" -eq 1 ]; do
    if [ "$DEMO" -eq 1 ]; then
      [ "$f" -lt 10 ] || break
    else
      kill -0 "$ACTIVE_PID" 2>/dev/null || break
    fi
    ch="${SPINNER_FRAMES[$((f % 10))]}"
    STATUS_LINE="${HW3}${ch}${RST} ${INK}${label}${RST}"
    render_tree "$action_id" "$ch"
    f=$((f + 1))
    sleep 0.08
  done

  if [ -n "$ACTIVE_PID" ]; then
    local result=0 err_line
    wait "$ACTIVE_PID" || result=$?
    ACTIVE_PID=""
    ACTIVE_GROUP=0
    if [ "$result" -ne 0 ]; then
      err_line=$(tail -n 1 "$ACTIVE_LOG" 2>/dev/null || true)
      remove_action_log
      action_error "${label%...} — ${err_line:-exit $result}"
      return 1
    fi
    remove_action_log
  fi

  STATUS_LINE="${GREEN}✓${RST} ${INK}${label%...}${RST}"
}

run_terminal_cmd() {
  local result=0
  stty icanon 2>/dev/null || true
  "$@" <&3 3<&- &
  ACTIVE_PID=$!
  wait "$ACTIVE_PID" || result=$?
  ACTIVE_PID=""
  start_tty || return 1
  return "$result"
} 3<&0

acq_print() {
  local color="$1" text="$2" delay="${3:-0.45}"
  print_line '  %s%s%s\n' "$color" "$text" "$RST"
  sleep "$delay"
}

demo_acquisition_preview() {
  local kind="$1" result=0
  clear_tree_area
  printf '%s' "$SHOW_CURSOR"
  print_line '  %s◆%s Mocked acquisition preview — demo sandbox, no network calls\n\n' "$HW3" "$RST"
  case "$kind" in
    acq_kaggle_ok)
      print_line '  %s$ gbox kaggle spawn vpskg%s\n' "$HW2" "$RST"
      acq_print "$BOLD$HW2" "Spawning kaggle box 'vpskg'..." 0.6
      acq_print "$INK" "├─ [+0s] Kaggle GPU quota: 30.00h remaining (refreshes 2026-12-12T00:00:00+00:00)"
      acq_print "$INK" "├─ [+0s] Pushing private Kaggle kernel 'astexlabs/gbox-vpskg' (T4, cloudflared)..."
      acq_print "$INK" "├─ [+8s] Waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to boot and open tunnel..." 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 16s/5m)' 0.7
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 48s/5m)' 0.7
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 1m20s/5m)' 0.7
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.RUNNING" (waited 1m36s/5m)' 0.7
      acq_print "$INK" "├─ [+1m40s] Configuring ~/.ssh/config host 'vpskg'..."
      acq_print "$INK" "├─ [+1m41s] Verifying SSH connectivity to 'vpskg'..."
      acq_print "$INK" "├─ [+1m52s] Registering 'vpskg' in Rex hosts..."
      acq_print "$GREEN$BOLD" "└─ [+1m52s] Done in 1m 52s" 0.5
      acq_print "$MUTED" "Box ready: vpskg (kaggle · T4 · cloudflared)" 0.3
      acq_print "$MUTED" "SSH: ssh vpskg · teardown: gbox box rm vpskg" 0.3
      STATUS_LINE="${GREEN}✓${RST} ${INK}Mocked acquisition finished — press enter on another preview to replay${RST}"
      ;;
    acq_kaggle_timeout)
      print_line '  %s$ gbox kaggle spawn vpskg%s\n' "$HW2" "$RST"
      acq_print "$BOLD$HW2" "Spawning kaggle box 'vpskg'..." 0.6
      acq_print "$INK" "├─ [+0s] Kaggle GPU quota: 30.00h remaining (refreshes 2026-12-12T00:00:00+00:00)"
      acq_print "$INK" "├─ [+0s] Pushing private Kaggle kernel 'astexlabs/gbox-vpskg' (T4, cloudflared)..."
      acq_print "$INK" "├─ [+8s] Waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to boot and open tunnel..." 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 16s/5m)' 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 48s/5m)' 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 1m20s/5m)' 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 2m24s/5m)' 0.6
      acq_print "$MUTED" '│   └─ astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED" (waited 4m32s/5m)' 0.6
      acq_print "$INK" "├─ [+5m00s] Rolling back Kaggle kernel 'astexlabs/gbox-vpskg' after failure..."
      acq_print "$RED$BOLD" "└─ [+5m00s] Failed after 5m 00s" 0.5
      acq_print "$RED" "Error: Timed out after 300s waiting for Kaggle kernel 'astexlabs/gbox-vpskg' to become ready." 0.4
      acq_print "$RED" 'Last Kaggle status: astexlabs/gbox-vpskg has status "KernelWorkerStatus.QUEUED"' 0.3
      acq_print "$RED" "Likely cause: the kernel stayed queued — Kaggle GPU capacity or weekly quota is the usual bottleneck (see \`gbox kaggle usage\` for remaining hours)" 0.3
      acq_print "$RED" "Try: retry with \`gbox kaggle spawn vpskg\`, raise --timeout, or switch GPU (\`gbox kaggle gpus\`, e.g. \`--gpu T4X2\`)" 0.3
      acq_print "$RED" "The kernel was rolled back (delete attempted) after this failure, so \`kaggle kernels status astexlabs/gbox-vpskg\` will not find it." 0.3
      acq_print "$MUTED" "--- Logs (tail) --- (no logs captured)" 0.3
      STATUS_LINE="${RED}✗${RST} ${INK}Mocked acquisition timed out — failure signals shown above${RST}"
      result=1
      ;;
    acq_colab_ok)
      print_line '  %s$ gbox colab spawn demo1 --gpu T4%s\n' "$HW2" "$RST"
      acq_print "$BOLD$HW2" "Spawning colab box 'demo1'..." 0.6
      acq_print "$INK" "├─ [+0s] Creating Colab session 'demo1' (T4)..." 0.6
      acq_print "$INK" "├─ [+18s] Testing native Colab SSH on 'demo1'..."
      acq_print "$INK" "├─ [+19s] Native Colab SSH unavailable (falling back to sshd + cloudflared)..."
      acq_print "$INK" "├─ [+20s] Bootstrapping 'demo1' (cloudflared + Rex)..." 0.6
      acq_print "$INK" "├─ [+44s] Waiting for DNS propagation of 'orange-lion-1234.trycloudflare.com'..."
      acq_print "$INK" "├─ [+48s] Verifying SSH tunnel to 'demo1'..."
      acq_print "$INK" "├─ [+58s] Registering 'demo1' in Rex hosts..."
      acq_print "$GREEN$BOLD" "└─ [+58s] Done in 58s" 0.5
      acq_print "$MUTED" "Box ready: demo1 (colab · T4 · cloudflared)" 0.3
      acq_print "$MUTED" "SSH: ssh demo1 · teardown: gbox box rm demo1" 0.3
      STATUS_LINE="${GREEN}✓${RST} ${INK}Mocked acquisition finished — press enter on another preview to replay${RST}"
      ;;
  esac
  print_line '\n  %sPress any key to return to setup...%s' "$MUTED" "$RST"
  KEY=""
  while [ -z "$KEY" ]; do
    read_key
  done
  printf '\n%s' "$HIDE_CURSOR"
  return "$result"
}

perform_action() {
  local act="$1"
  case "$act" in
    gbox_install|colab_install|kaggle_install)
      if [ "$HAS_UV" -eq 0 ]; then
        action_error "Install uv first (expand uv above)"
        return 1
      fi
      ;;
    colab_auth)
      if [ "$HAS_COLAB" -eq 0 ]; then
        action_error "Install the Colab CLI before signing in"
        return 1
      fi
      ;;
    kaggle_auth)
      if [ "$HAS_KAGGLE" -eq 0 ]; then
        action_error "Install the Kaggle CLI before signing in"
        return 1
      fi
      ;;
  esac

  case "$act" in
    uv_install)
      run_action_cmd "$act" "Installing uv..." bash -o pipefail -c 'curl -fsSL --proto "=https" --proto-redir "=https" --tlsv1.2 https://astral.sh/uv/install.sh | sh' || return 1
      HAS_UV=1; UV_VER="uv 0.11.23"
      ;;
    uv_path)
      local rc_file sh_name line
      rc_file=$(detect_shell_rc)
      sh_name=$(basename "${SHELL:-zsh}")
      line='export PATH="$HOME/.local/bin:$PATH"'
      [ "$sh_name" = "fish" ] && line='fish_add_path "$HOME/.local/bin"'
      if [ "$DEMO" -eq 1 ]; then
        run_action_cmd "$act" "Adding ~/.local/bin to $rc_file..." true || return 1
      elif ! mkdir -p "$(dirname "$rc_file")" 2>/dev/null ||
        { ! grep -Fq '.local/bin' "$rc_file" 2>/dev/null &&
          ! (printf '\n# Added by gbox installer\n%s\n' "$line" >> "$rc_file") 2>/dev/null; }; then
        action_error "Cannot update $rc_file"
        return 1
      else
        STATUS_LINE="${GREEN}✓${RST} ${INK}Updated $rc_file${RST}"
      fi
      HAS_PATH=1
      ;;
    ssh_gen)
      if [ "$HAS_SSH_KEY" -eq 1 ]; then
        STATUS_LINE="${GREEN}✓${RST} ${INK}SSH key ready at $SSH_KEY_PATH${RST}"
        return 0
      fi
      if [ "$DEMO" -eq 0 ] &&
        ! (mkdir -p "$HOME/.ssh" && chmod 0700 "$HOME/.ssh") 2>/dev/null; then
        action_error "Cannot prepare $HOME/.ssh"
        return 1
      fi
      run_action_cmd "$act" "Generating ~/.ssh/id_ed25519..." \
        ssh-keygen -t ed25519 -f "$HOME/.ssh/id_ed25519" -N "" -C "gbox@$(hostname -s 2>/dev/null || echo local)" || return 1
      HAS_SSH_KEY=1; SSH_KEY_PATH="$HOME/.ssh/id_ed25519"
      ;;
    cf_install)
      if [ "$DEMO" -eq 1 ] || { [ "$OS_NAME" = "macOS" ] && command -v brew >/dev/null 2>&1; }; then
        run_action_cmd "$act" "Installing cloudflared via Homebrew..." brew install cloudflared || return 1
      elif [ "$OS_NAME" = "Linux" ]; then
        local cf_arch="amd64"
        case "$ARCH_NAME" in arm64|aarch64) cf_arch="arm64" ;; esac
        run_action_cmd "$act" "Downloading cloudflared (linux-$cf_arch)..." bash -c '
          mkdir -p "$1" &&
          tmp=$(mktemp "$1/.cloudflared.XXXXXX") &&
          trap '\''rm -f -- "$tmp"'\'' EXIT &&
          curl -fsSL --proto "=https" --proto-redir "=https" --tlsv1.2 "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-$2" -o "$tmp" &&
          chmod 0755 "$tmp" &&
          mv -f -- "$tmp" "$1/cloudflared" &&
          trap - EXIT
        ' bash "$LOCAL_BIN" "$cf_arch" || return 1
      else
        action_error "Install cloudflared from developers.cloudflare.com"
        return 1
      fi
      HAS_CF=1; CF_VER="latest"
      ;;
    gbox_install)
      if [ -n "$GBOX_LOCAL_SRC" ]; then
        case "$GBOX_LOCAL_SRC" in
          -*)
            action_error "GBOX_LOCAL_SRC must not start with '-'"
            return 1
            ;;
        esac
        run_action_cmd "$act" "Installing gbox from $GBOX_LOCAL_SRC..." uv tool install --force --editable "$GBOX_LOCAL_SRC" || return 1
      else
        if [ "$DEMO" -eq 0 ] && ! command -v git >/dev/null 2>&1; then
          if [ "$OS_NAME" = "Linux" ] && command -v apt-get >/dev/null 2>&1; then
            if [ "$(id -u)" -eq 0 ]; then
              run_action_cmd "$act" "Installing Git..." env DEBIAN_FRONTEND=noninteractive apt-get install -y git || return 1
            elif command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
              run_action_cmd "$act" "Installing Git..." sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y git || return 1
            else
              action_error "Git is required. Install git and retry."
              return 1
            fi
          else
            action_error "Git is required. Install git and retry."
            return 1
          fi
        fi
        case "$GBOX_REPO_URL" in
          git+https://|https://|git+https://*[[:space:]]*|https://*[[:space:]]*|git+https://*[[:cntrl:]]*|https://*[[:cntrl:]]*|git+https://*\?*|https://*\?*|git+https://*#*|https://*#*)
            action_error "GBOX_REPO_URL must be a valid git+https:// or https:// URL"
            return 1
            ;;
          git+https://*://*|https://*://*)
            action_error "GBOX_REPO_URL must be a valid git+https:// or https:// URL"
            return 1
            ;;
          git+https://*|https://*)
            _repo_inner="${GBOX_REPO_URL#git+}"
            _repo_inner="${_repo_inner#https://}"
            _repo_host="${_repo_inner%%/*}"
            case "$_repo_host" in
              ''|*@*)
                action_error "GBOX_REPO_URL must not contain credentials or an empty host"
                return 1
                ;;
            esac
            ;;
          *)
            action_error "GBOX_REPO_URL must use git+https:// or https://"
            return 1
            ;;
        esac
        run_action_cmd "$act" "Installing latest gbox..." uv tool install --force "$GBOX_REPO_URL" || return 1
      fi
      HAS_GBOX=1; GBOX_VER="gbox 0.1.0"
      ;;
    gbox_doctor)
      if [ "$DEMO" -eq 1 ]; then
        run_action_cmd "$act" "Running gbox doctor..." true || return 1
        STATUS_LINE="${GREEN}✓${RST} ${INK}gbox doctor: all configured components healthy${RST}"
      elif command -v gbox >/dev/null 2>&1; then
        clear_tree_area
        printf '%s' "$SHOW_CURSOR"
        run_terminal_cmd gbox doctor || true
        print_line '\n  %sPress any key to return to setup...%s' "$MUTED" "$RST"
        KEY=""
        while [ -z "$KEY" ]; do
          read_key
        done
        printf '\n%s' "$HIDE_CURSOR"
      else
        action_error "Install gbox first"
        return 1
      fi
      ;;
    colab_install)
      run_action_cmd "$act" "Installing / updating google-colab-cli..." uv tool install -U google-colab-cli || return 1
      HAS_COLAB=1; COLAB_VER="0.8.0"
      ;;
    colab_auth)
      if [ "$DEMO" -eq 1 ]; then
        run_action_cmd "$act" "Signing in to Google Colab (browser OAuth)..." true || return 1
      else
        clear_tree_area
        printf '%s' "$SHOW_CURSOR"
        print_line '  %s◆%s Launching Google Colab OAuth sign-in...\n\n' "$HW3" "$RST"
        local result=0
        run_terminal_cmd colab usage || result=$?
        printf '%s' "$HIDE_CURSOR"
        if [ "$result" -ne 0 ]; then
          action_error "Colab sign-in did not complete"
          return 1
        fi
        STATUS_LINE="${GREEN}✓${RST} ${INK}Google Colab authenticated${RST}"
      fi
      HAS_COLAB_AUTH=1
      ;;
    kaggle_install)
      run_action_cmd "$act" "Installing / updating kaggle CLI..." uv tool install -U --with six kaggle || return 1
      HAS_KAGGLE=1; KAGGLE_VER="Kaggle CLI 2.2.5"
      ;;
    kaggle_auth)
      if [ "$DEMO" -eq 1 ]; then
        run_action_cmd "$act" "Signing in to Kaggle (browser login)..." true || return 1
      else
        clear_tree_area
        printf '%s' "$SHOW_CURSOR"
        print_line '  %s◆%s Launching Kaggle sign-in...\n\n' "$HW3" "$RST"
        local result=0
        run_terminal_cmd kaggle auth login || result=$?
        printf '%s' "$HIDE_CURSOR"
        if [ "$result" -ne 0 ]; then
          action_error "Kaggle sign-in did not complete"
          return 1
        fi
        STATUS_LINE="${GREEN}✓${RST} ${INK}Kaggle authenticated${RST}"
      fi
      HAS_KAGGLE_AUTH=1
      ;;
    rex_link)
      if [ "$REX_NEEDS_LINK" -eq 1 ]; then
        if [ "$DEMO" -eq 1 ]; then
          run_action_cmd "$act" "Symlinking Rex.app CLI → ~/.local/bin/rex..." true || return 1
        elif ! (mkdir -p "$LOCAL_BIN" && [ ! -d "$LOCAL_BIN/rex" ] && ln -sf "$REX_APP_BIN" "$LOCAL_BIN/rex") 2>/dev/null; then
          action_error "Cannot link $LOCAL_BIN/rex"
          return 1
        else
          STATUS_LINE="${GREEN}✓${RST} ${INK}Linked ~/.local/bin/rex → Rex.app${RST}"
        fi
        REX_NEEDS_LINK=0; REX_INFO="rex 1.0.1-preview.1"
      else
        STATUS_LINE="${GREEN}✓${RST} ${INK}Rex CLI is ready ($REX_INFO)${RST}"
      fi
      ;;
    rex_info)
      STATUS_LINE="${HW2}·${RST} ${INK}Download Rex.app at https://superlogical.com (gbox also works over plain SSH)${RST}"
      ;;
    ts_set)
      set_tailscale_key
      ;;
    ts_clear)
      if [ "$DEMO" -eq 0 ] && ! gbox config unset tailscale_auth_key >/dev/null 2>&1; then
        action_error "Could not clear the Tailscale auth key"
        return 1
      fi
      HAS_TS_KEY=0
      STATUS_LINE="${GREEN}✓${RST} ${INK}Cleared Tailscale auth key${RST}"
      ;;
    acq_kaggle_ok|acq_kaggle_timeout|acq_colab_ok)
      if [ "$DEMO" -eq 1 ]; then
        demo_acquisition_preview "$act" || return 1
      else
        action_error "Acquisition previews run in the demo sandbox (rerun with --demo)"
        return 1
      fi
      ;;
  esac
}

set_tailscale_key() {
  local ts_key="" prompt_stty
  if ! prompt_stty=$(stty -g 2>/dev/null) || ! stty intr undef 2>/dev/null; then
    action_error "Cannot configure hidden input"
    return 1
  fi
  local was_expanded="${NODE_EXPANDED[7]}"
  NODE_EXPANDED[7]=1
  TS_PROMPT=1
  TS_INPUT_LEN=0
  STATUS_LINE="${HW2}·${RST} ${MUTED}Paste Tailscale auth key (tskey-...) — enter to save, esc to cancel${RST}"
  rebuild_rows
  select_row 7 "ts_set"

  while true; do
    TS_INPUT_LEN=${#ts_key}
    render_tree
    read_key secret
    case "$KEY" in
      ESC|QUIT|$'\003') ts_key=""; break ;;
      REDRAW) REDRAW=1 ;;
      ENTER) break ;;
      $'\177'|$'\010') ts_key="${ts_key%?}" ;;
      SPACE) ts_key="$ts_key " ;;
      ?) ts_key="$ts_key$KEY" ;;
    esac
  done
  TS_PROMPT=0
  TS_INPUT_LEN=0
  stty "$prompt_stty" 2>/dev/null || true
  NODE_EXPANDED[7]="$was_expanded"

  case "$ts_key" in
    '')
      if [ "$HAS_TS_KEY" -eq 1 ]; then
        STATUS_LINE="${MUTED}· Cancelled — keeping the existing Tailscale auth key${RST}"
      else
        STATUS_LINE="${MUTED}· Cancelled — keeping zero-secret cloudflared transport${RST}"
      fi
      ;;
    tskey-?*)
      if [ "$DEMO" -eq 0 ]; then
        if [ "$HAS_GBOX" -eq 0 ]; then
          action_error "Install gbox first before setting config"
          return 1
        fi
        if ! gbox config set tailscale_auth_key "$ts_key" >/dev/null 2>&1; then
          action_error "Could not save the Tailscale auth key"
          return 1
        fi
      fi
      HAS_TS_KEY=1
      STATUS_LINE="${GREEN}✓${RST} ${INK}Saved Tailscale auth key${RST}"
      ;;
    *)
      action_error "Tailscale auth keys must start with tskey-"
      return 1
      ;;
  esac
}

execute_action() {
  local result=0
  perform_action "$1" || result=$?
  if [ "$DEMO" -eq 0 ]; then
    detect_system
  fi
  return "$result"
}

select_row() {
  local node="$1" action="$2" row=0
  while [ "$row" -lt "${#ROW_KIND[@]}" ]; do
    if [ "${ROW_NODE[$row]}" = "$node" ]; then
      if [ "${ROW_KIND[$row]}" = "node" ]; then
        CURSOR=$row
      fi
      if [ "${ROW_ACTION[$row]}" = "$action" ]; then
        CURSOR=$row
        return
      fi
    fi
    row=$((row + 1))
  done
}

action_ready() {
  case "$1" in
    uv_install) [ "$HAS_UV" -eq 1 ] ;;
    uv_path) [ "$HAS_PATH" -eq 1 ] ;;
    ssh_gen) [ "$HAS_SSH_KEY" -eq 1 ] ;;
    cf_install) [ "$HAS_CF" -eq 1 ] ;;
    gbox_install) [ "$HAS_GBOX" -eq 1 ] ;;
    colab_install) [ "$HAS_COLAB" -eq 1 ] ;;
    kaggle_install) [ "$HAS_KAGGLE" -eq 1 ] ;;
    rex_link) [ "$REX_NEEDS_LINK" -eq 0 ] ;;
  esac
}

run_install_all() {
  local seq=("0:uv_install" "0:uv_path" "1:ssh_gen" "2:cf_install"
             "3:gbox_install" "4:colab_install" "5:kaggle_install" "6:rex_link")
  local origin_node="${ROW_NODE[$CURSOR]}" origin_action="${ROW_ACTION[$CURSOR]}"
  local item nid act failed=0 last_error=""
  for item in "${seq[@]}"; do
    nid="${item%%:*}"
    act="${item#*:}"
    if action_ready "$act"; then
      continue
    fi

    select_row "$nid" "$act"
    if [ "$LIVE" -eq 1 ]; then
      render_tree
    fi
    local result=0
    execute_action "$act" || result=$?
    if [ "$result" -ne 0 ] || ! action_ready "$act"; then
      if [ "$result" -eq 0 ]; then
        action_error "${NODE_NAMES[$nid]} is still unavailable after setup" || true
      fi
      failed=$((failed + 1))
      last_error="$STATUS_LINE"
      if [ "$LIVE" -eq 0 ]; then
        print_line '  %s\n' "$STATUS_LINE"
      fi
    fi
    rebuild_rows
  done
  rebuild_rows
  select_row "$origin_node" "$origin_action"
  if [ "$failed" -gt 0 ]; then
    STATUS_LINE="${RED}Setup incomplete (${failed} steps). ${RST}$last_error"
    return 1
  fi
  STATUS_LINE="${GREEN}✓${RST} ${INK}Recommended tools ready · press enter on Colab or Kaggle to sign in${RST}"
}

# ── Keypress Reader ───────────────────────────────────────────────────────────

KEY=""
PENDING_CHAR=""
ESC_TIMEOUT=1
if [ "${BASH_VERSINFO[0]}" -ge 4 ]; then
  ESC_TIMEOUT=0.05
fi

read_key() {
  local LC_ALL=C
  local k="" part="" sequence="" mouse_byte
  KEY=""
  if [ -n "$PENDING_CHAR" ]; then
    k="$PENDING_CHAR"
    PENDING_CHAR=""
  elif ! IFS= read -rsn1 -t 1 k 2>/dev/null; then
    return 0
  fi

  case "$k" in
    $'\033')
      if [ "${1:-}" = "secret" ]; then
        KEY=ESC
        return 0
      fi
      if ! IFS= read -rsn1 -t "$ESC_TIMEOUT" part 2>/dev/null; then
        KEY=ESC
        return 0
      fi
      case "$part" in
        '['|'O') ;;
        *)
          PENDING_CHAR="${part:-$'\n'}"
          KEY=ESC
          return 0
          ;;
      esac
      local introducer="$part"
      while true; do
        IFS= read -rsn1 -t "$ESC_TIMEOUT" part 2>/dev/null || return 0
        case "$part" in
          [$'\x40'-$'\x7e']) break ;;
          [$'\x20'-$'\x3f']) sequence="$sequence$part" ;;
          *) return 0 ;;
        esac
      done
      # X10 mouse reports carry three bytes beyond the CSI M introducer.
      if [ "$introducer$sequence$part" = '[M' ]; then
        for mouse_byte in 1 2 3; do
          IFS= read -rsn1 -t "$ESC_TIMEOUT" part 2>/dev/null || break
        done
        return 0
      fi
      case "$sequence" in
        ''|1\;[0-9]|1\;[0-9][0-9])
          case "$part" in
            A) KEY=UP ;;
            B) KEY=DOWN ;;
            C) KEY=RIGHT ;;
            D) KEY=LEFT ;;
          esac
          ;;
      esac
      ;;
    $'\004') KEY=QUIT ;;
    $'\014') KEY=REDRAW ;;
    ''|$'\n'|$'\r') KEY=ENTER ;;
    ' ') KEY=SPACE ;;
    *) KEY="$k" ;;
  esac
}

flush_input() {
  PENDING_CHAR=""
  local settings
  if settings=$(stty -g 2>/dev/null) && stty -icanon min 0 time 0 2>/dev/null; then
    dd bs=1 of=/dev/null 2>/dev/null || true
    stty "$settings" 2>/dev/null || true
  fi
}

collapse_node() {
  local node="$1"
  NODE_EXPANDED[$node]=0
  rebuild_rows
  select_row "$node" ""
}

# ── Main Loop ─────────────────────────────────────────────────────────────────

read_terminal_size
print_banner
detect_system
rebuild_rows

if [ "$DRY_RUN" -eq 1 ]; then
  STATUS_LINE="${MUTED}Dry run · use --yes to install with defaults${RST}"
  render_tree
  printf '\n'
  exit 0
fi

if [ "$DEMO" -eq 1 ] && [ "$IS_TTY" -eq 0 ] && [ "$YES" -eq 0 ]; then
  STATUS_LINE="${MUTED}Static demo · use a terminal or --demo --yes${RST}"
  render_tree
  printf '\n'
  exit 0
fi

setup_status=0
if [ "$LIVE" -eq 0 ]; then
  run_install_all || setup_status=$?
  CURSOR=$(( ${#ROW_KIND[@]} - 1 ))
  render_tree
else
  if [ "$HAS_GBOX" -eq 0 ]; then
    AUTO_GBOX_TRIED=1
    rebuild_rows
    if [ "$HAS_UV" -eq 0 ]; then
      execute_action "uv_install" || true
    fi
    if [ "$HAS_UV" -eq 1 ] && [ "$HAS_PATH" -eq 0 ]; then
      execute_action "uv_path" || true
    fi
    if [ "$HAS_UV" -eq 1 ]; then
      execute_action "gbox_install" || true
    fi
    if [ "$HAS_GBOX" -eq 0 ]; then
      AUTO_GBOX_TRIED=0
    fi
    rebuild_rows
  fi
  while true; do
    render_tree
    while true; do
      read_key
      if [ -n "$KEY" ] || [ "$REDRAW" -eq 1 ]; then
        break
      fi
    done
    count=${#ROW_KIND[@]}
    kind="${ROW_KIND[$CURSOR]}"
    nid="${ROW_NODE[$CURSOR]}"
    act="${ROW_ACTION[$CURSOR]}"

    case "$KEY" in
      UP|k|K)
        CURSOR=$(( (CURSOR - 1 + count) % count ))
        ;;
      DOWN|j|J)
        CURSOR=$(( (CURSOR + 1) % count ))
        ;;
      RIGHT|l|L)
        if [ "$kind" = "node" ]; then
          NODE_EXPANDED[$nid]=1
          rebuild_rows
        fi
        ;;
      LEFT|h|H)
        if [ "$kind" != "finish" ]; then
          collapse_node "$nid"
        fi
        ;;
      ESC)
        if [ "$kind" != "finish" ] && [ "${NODE_EXPANDED[$nid]}" -eq 1 ]; then
          collapse_node "$nid"
        else
          for ((nid=8; nid>=0; nid--)); do
            if [ "${NODE_EXPANDED[$nid]}" -eq 1 ]; then
              collapse_node "$nid"
              break
            fi
          done
          [ "$nid" -ge 0 ] || break
        fi
        ;;
      ENTER|SPACE)
        if [ "$kind" = "node" ]; then
          get_primary_action "$nid"
          if [ -n "$PRIMARY_ACT" ] && [ "${NODE_EXPANDED[$nid]}" -eq 0 ]; then
            step_ok=0
            execute_action "$PRIMARY_ACT" || step_ok=$?
            # For uv, chain PATH setup automatically so one Enter finishes uv completely
            if [ "$step_ok" -eq 0 ] && [ "$PRIMARY_ACT" = "uv_install" ] && [ "$HAS_UV" -eq 1 ] && [ "$HAS_PATH" -eq 0 ]; then
              execute_action "uv_path" || step_ok=$?
            fi
            rebuild_rows
            get_primary_action "$nid"
            if [ "$step_ok" -eq 0 ] && [ -n "$PRIMARY_ACT" ]; then
              NODE_EXPANDED[$nid]=1
              rebuild_rows
              select_row "$nid" "$PRIMARY_ACT"
            else
              select_row "$nid" ""
              if [ "$step_ok" -eq 0 ] && [ $((CURSOR + 1)) -lt "${#ROW_KIND[@]}" ]; then
                CURSOR=$((CURSOR + 1))
              fi
            fi
            flush_input
          else
            NODE_EXPANDED[$nid]=$((1 - NODE_EXPANDED[nid]))
            rebuild_rows
          fi
        elif [ "$kind" = "action" ]; then
          step_ok=0
          execute_action "$act" || step_ok=$?
          rebuild_rows
          select_row "$nid" "$act"
          if [ "$step_ok" -eq 0 ] && [ $((CURSOR + 1)) -lt "${#ROW_KIND[@]}" ]; then
            CURSOR=$((CURSOR + 1))
          fi
          flush_input
        else
          get_next_required_step
          if [ -n "$NEXT_REQ_ACT" ]; then
            execute_action "$NEXT_REQ_ACT" || true
            if [ "$NEXT_REQ_ACT" = "uv_install" ] && [ "$HAS_UV" -eq 1 ] && [ "$HAS_PATH" -eq 0 ]; then
              execute_action "uv_path" || true
            fi
            rebuild_rows
            CURSOR=$(( ${#ROW_KIND[@]} - 1 ))
            flush_input
          else
            break
          fi
        fi
        ;;
      a|A)
        run_install_all || true
        flush_input
        ;;
      REDRAW) REDRAW=1 ;;
      q|Q|QUIT) break ;;
    esac
  done
  printf '%s' "$SHOW_CURSOR"
fi

# ── Final Quick-Start Card ────────────────────────────────────────────────────

read_terminal_size
if [ "$HAS_GBOX" -eq 0 ]; then
  print_line '\n  %sSetup closed.%s\n' "$MUTED" "$RST"
  exit "$setup_status"
fi

card_width=$((TERM_COLS - 5))
[ "$card_width" -ge 1 ] || card_width=1
[ "$card_width" -le 58 ] || card_width=58
card_rule=""
for ((i=0; i<card_width; i++)); do
  card_rule="${card_rule}─"
done

quick_start_row() {
  local text="$1" note="${2:-}"
  if [ "$card_width" -eq 58 ] && [ -n "$note" ]; then
    print_line '  %s│%s  %s%-35s%s %s%-19s%s %s│%s\n' \
      "$HW3" "$RST" "$HW2" "$text" "$RST" "$MUTED" "$note" "$RST" "$HW3" "$RST"
  else
    local width=$((card_width - 3))
    [ "$width" -ge 0 ] || width=0
    print_line '  %s│%s  %s%-*.*s%s %s│%s\n' \
      "$HW3" "$RST" "${3:-$HW2}" "$width" "$width" "$text" "$RST" "$HW3" "$RST"
  fi
}

print_line '\n  %s╭%s╮%s\n' "$HW3" "$card_rule" "$RST"
quick_start_row "gbox is ready." "" "$BOLD$INK"
quick_start_row ""
quick_start_row "gbox colab spawn mybox --gpu T4" "# Colab GPU + Rex"
quick_start_row "gbox kaggle spawn kbox --gpu T4" "# Kaggle (30m idle)"
quick_start_row "gbox usage" "# Check GPU quotas"
quick_start_row "gbox box ls --check" "# List & check"
quick_start_row "gbox box rm <name>" "# Clean teardown"
print_line '  %s╰%s╯%s\n\n' "$HW3" "$card_rule" "$RST"
exit "$setup_status"
