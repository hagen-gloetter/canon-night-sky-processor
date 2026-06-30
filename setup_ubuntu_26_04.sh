#!/usr/bin/env bash
set -Eeuo pipefail

# Setup for Ubuntu 26.04 LTS
# - installs system packages via apt
# - creates ./venv
# - installs Python dependencies from requirements.txt
# - verifies ffmpeg and core Python modules

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${SCRIPT_DIR}/.venv"
REQ_FILE="${SCRIPT_DIR}/requirements.txt"
PYTHON_BIN="${PYTHON_BIN:-python3}"

log()  { printf '\033[1;34m[INFO]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[WARN]\033[0m %s\n' "$*"; }
err()  { printf '\033[1;31m[ERR ]\033[0m %s\n' "$*" >&2; }

if [[ ! -f "${REQ_FILE}" ]]; then
  err "requirements.txt not found: ${REQ_FILE}"
  exit 2
fi

if ! command -v apt-get >/dev/null 2>&1; then
  err "This script is intended for Ubuntu/Debian systems with apt-get."
  exit 2
fi

if [[ $EUID -ne 0 ]]; then
  SUDO=sudo
else
  SUDO=
fi

if ! command -v "${PYTHON_BIN}" >/dev/null 2>&1; then
  err "Python interpreter not found: ${PYTHON_BIN}"
  exit 2
fi

log "Updating package index..."
${SUDO} apt-get update

log "Installing system packages for Ubuntu 26.04..."
${SUDO} apt-get install -y \
  python3 python3-pip python3-venv python3-dev \
  ffmpeg libraw-dev build-essential pkg-config

log "Creating virtual environment: ${VENV_DIR}"
"${PYTHON_BIN}" -m venv "${VENV_DIR}"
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
