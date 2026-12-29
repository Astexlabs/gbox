#!/usr/bin/env sh
# gbox bootstrap installer — hosted at https://gbox.astexlabs.com/install.sh
# Usage: curl -fsSL https://gbox.astexlabs.com/install.sh | sh

set -eu

GBOX_BASE_URL="${GBOX_BASE_URL:-https://gbox.astexlabs.com}"
MAIN_SCRIPT_NAME="main.sh"
DRY_RUN=0
NON_INTERACTIVE=0

parse_flags() {
  help_requested=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --yes|-y|--non-interactive) NON_INTERACTIVE=1 ;;
      --dry-run) DRY_RUN=1 ;;
      --demo) ;;
      --help|-h) help_requested=1 ;;
      --base-url|--local-src|--base-url=*|--local-src=*)
        flag=${1%%=*}
        case "$1" in
          *=*) value=${1#*=} ;;
          *) value=${2:-} ;;
        esac
        case "$value" in
          ''|-*) printf 'gbox installer: %s requires a value\n' "$flag" >&2; return 2 ;;
        esac
        if [ "$flag" = "--base-url" ]; then
          GBOX_BASE_URL="$value"
        fi
        case "$1" in *=*) ;; *) shift ;; esac
        ;;
      *) printf 'gbox installer: unknown option: %s\n' "$1" >&2; return 2 ;;
    esac
    shift
  done

  if [ "$help_requested" -eq 1 ]; then
    cat <<'EOF'
gbox installer

Usage:
  curl -fsSL https://gbox.astexlabs.com/install.sh | sh
  curl -fsSL https://gbox.astexlabs.com/install.sh | sh -s -- [OPTIONS]

Options:
  -y, --yes            Non-interactive mode (accept defaults, skip auth prompts)
      --non-interactive Alias for --yes
      --dry-run        Inspect system and show what would be installed/updated
      --demo           Run a sandboxed visual demo (interactive, changes nothing)
      --base-url URL   Override base URL for fetching main.sh
      --local-src PATH Install gbox from a local directory instead of GitHub
  -h, --help           Show this help message
EOF
    exit 0
  fi
}
parse_flags "$@"

# Color setup (respect NO_COLOR)
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-}" != "dumb" ]; then
  C_RESET=$(printf '\033[0m')
  C_BOLD=$(printf '\033[1m')
  C_DIM=$(printf '\033[2m')
  C_CYAN=$(printf '\033[38;5;45m')
  C_GREEN=$(printf '\033[38;5;78m')
  C_RED=$(printf '\033[38;5;203m')
else
  C_RESET="" C_BOLD="" C_DIM="" C_CYAN="" C_GREEN="" C_RED=""
fi

err() { printf '%s✗%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }

OS_RAW=$(uname -s 2>/dev/null || echo "unknown")
ARCH_RAW=$(uname -m 2>/dev/null || echo "unknown")

case "$OS_RAW" in
  Darwin) OS_NAME="macOS" ;;
  Linux)  OS_NAME="Linux" ;;
  *)
    err "Unsupported operating system: $OS_RAW (gbox supports macOS and Linux)."
    exit 1
    ;;
esac

case "$ARCH_RAW" in
  arm64|aarch64) ARCH_NAME="arm64" ;;
  x86_64|amd64)  ARCH_NAME="x86_64" ;;
  *)
    err "Unsupported CPU architecture: $ARCH_RAW."
    exit 1
    ;;
esac

if ! command -v bash >/dev/null 2>&1; then
  err "bash is required to run the interactive gbox setup. Please install bash and retry."
  exit 1
fi

TMPDIR_GBOX=""
child_pid=""
cleanup() {
  if [ -n "$TMPDIR_GBOX" ]; then
    rm -rf -- "$TMPDIR_GBOX"
  fi
}
stop() {
  trap '' INT TERM HUP QUIT
  if [ -n "$child_pid" ]; then
    kill -TERM "$child_pid" 2>/dev/null || true
    wait "$child_pid" || true
  fi
  exit "$1"
}
trap cleanup EXIT
trap 'stop 130' INT
trap 'stop 143' TERM
trap 'stop 129' HUP
trap 'stop 131' QUIT
if ! TMPDIR_GBOX=$(mktemp -d "${TMPDIR:-/tmp}/gbox-install.XXXXXX" 2>/dev/null); then
  err "Cannot create a temporary directory in ${TMPDIR:-/tmp}."
  exit 1
fi

MAIN_PATH="$TMPDIR_GBOX/$MAIN_SCRIPT_NAME"

# Allow local testing when run directly from a checkout containing main.sh
SCRIPT_DIR=""
if [ -n "${0:-}" ] && [ -f "$0" ]; then
  SCRIPT_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
fi

if [ -n "$SCRIPT_DIR" ] && [ -f "$SCRIPT_DIR/$MAIN_SCRIPT_NAME" ] && [ "${GBOX_BASE_URL}" = "https://domain.tld" ]; then
  cp "$SCRIPT_DIR/$MAIN_SCRIPT_NAME" "$MAIN_PATH"
else
  MAIN_URL="${GBOX_BASE_URL%/}/$MAIN_SCRIPT_NAME"
  case "$GBOX_BASE_URL" in
    https://*[[:space:]]*|https://*[[:cntrl:]]*|https://*@*|https://*\?*|https://*#*|https:///*|https://)
      err "GBOX_BASE_URL must be a valid https:// base URL without credentials, query, fragment, or control characters."
      exit 1
      ;;
    https://*) ;;
    *)
      err "GBOX_BASE_URL must use https://."
      exit 1
      ;;
  esac
  printf '%s◆%s %sgbox%s %s·%s %s (%s) %s— fetching interactive setup...%s\n' \
    "$C_CYAN" "$C_RESET" "$C_BOLD" "$C_RESET" "$C_DIM" "$C_RESET" \
    "$OS_NAME" "$ARCH_NAME" "$C_DIM" "$C_RESET"

  if command -v curl >/dev/null 2>&1; then
    if ! curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 --connect-timeout 10 --max-time 60 --retry 3 --retry-delay 1 -o "$MAIN_PATH" -- "$MAIN_URL"; then
      err "Failed to download main.sh from configured base URL."
      exit 1
    fi
  elif command -v wget >/dev/null 2>&1; then
    if wget --version 2>/dev/null | grep -qi 'GNU Wget'; then
      if ! wget --secure-protocol=TLSv1_2 --max-redirect=0 -qO "$MAIN_PATH" -- "$MAIN_URL"; then
        err "Failed to download main.sh from configured base URL."
        exit 1
      fi
    else
      err "curl is required for TLS-enforced downloads (BusyBox wget cannot enforce HTTPS-only redirects)."
      exit 1
    fi
  else
    err "Neither curl nor wget is installed. Install curl and retry."
    exit 1
  fi
fi

# Basic integrity sanity check before execution
if [ ! -s "$MAIN_PATH" ] || ! grep -qx '# GBOX_MAIN_INSTALLER' "$MAIN_PATH" || ! bash -n "$MAIN_PATH"; then
  err "Downloaded setup script is invalid or incomplete."
  exit 1
fi

export GBOX_INSTALL_OS="$OS_NAME"
export GBOX_INSTALL_ARCH="$ARCH_NAME"
export GBOX_BASE_URL

# Reattach /dev/tty when piped (`curl ... | sh`) so interactive prompts work
if [ "$NON_INTERACTIVE" -eq 0 ] && [ "$DRY_RUN" -eq 0 ] && [ ! -t 0 ] && (exec </dev/tty) 2>/dev/null; then
  exec 3</dev/tty
else
  exec 3<&0
fi
bash "$MAIN_PATH" "$@" <&3 3<&- &
child_pid=$!
exec 3<&-
child_status=0
wait "$child_pid" || child_status=$?
child_pid=""
exit "$child_status"
