#!/usr/bin/env bash
set -Eeuo pipefail

# Setup for macOS
# - ensures Xcode Command Line Tools are present
# - installs Homebrew if missing
# - installs python, ffmpeg, pkgconf, libraw via brew
# - creates ./.venv
# - installs Python dependencies from requirements.txt
# - verifies ffmpeg and core Python modules

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
REQ_FILE="${SCRIPT_DIR}/requirements.txt"
BREW_PY_BIN=""

log()  { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[ERR ]\033[0m %s\n' "$*" >&2; }

if [[ ! -f "${REQ_FILE}" ]]; then
  err "requirements.txt not found: ${REQ_FILE}"
  exit 2
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  err "This script is intended for macOS."
  exit 2
fi

if ! xcode-select -p >/dev/null 2>&1; then
  log "Installing Xcode Command Line Tools..."
  xcode-select --install || true
  warn "If a GUI prompt appears, complete the installation, then re-run this script if needed."
fi

if ! command -v brew >/dev/null 2>&1; then
  log "Homebrew not found. Installing Homebrew..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
fi

# Ensure brew shell environment is available in this shell
if [[ -x /opt/homebrew/bin/brew ]]; then
  eval "$(/opt/homebrew/bin/brew shellenv)"
elif [[ -x /usr/local/bin/brew ]]; then
  eval "$(/usr/local/bin/brew shellenv)"
fi

log "Updating Homebrew..."
brew update

log "Installing brew packages..."
brew install python ffmpeg pkgconf libraw

if brew --prefix python >/dev/null 2>&1; then
  BREW_PY_BIN="$(brew --prefix python)/bin/python3"
else
  BREW_PY_BIN="$(command -v python3)"
fi

if [[ -z "${BREW_PY_BIN}" || ! -x "${BREW_PY_BIN}" ]]; then
  err "Could not determine a usable python3 interpreter."
  exit 2
fi

log "Creating virtual environment: ${VENV_DIR}"
"${BREW_PY_BIN}" -m venv "${VENV_DIR}"
# shellcheck disable=SC1091
source "${VENV_DIR}/bin/activate"

log "Upgrading pip/setuptools/wheel..."
python -m pip install --upgrade pip setuptools wheel

log "Installing Python dependencies..."
python -m pip install -r "${REQ_FILE}"

log "Verifying Python modules..."
python - <<'PY'
import importlib
mods = ["numpy", "PIL", "rawpy", "piexif", "exifread"]
for name in mods:
    m = importlib.import_module(name)
    print(f"OK: {name} -> {getattr(m, '__file__', 'built-in')}")
PY

if command -v ffmpeg >/dev/null 2>&1; then
  log "ffmpeg found: $(command -v ffmpeg)"
  ffmpeg -version | head -n 1
else
  warn "ffmpeg not found in PATH. MP4 generation will not work."
fi

cat <<EOF

Setup finished successfully.

Activate the virtual environment with:
  source "${VENV_DIR}/bin/activate"

Example:
  python3 canon_batch_tone.py /path/to/input --preset 2
  python3 canon_batch_tone.py /path/to/input --preset 2 --make-mp4 --video-codec h264 --fps 24 --deflicker
EOF
