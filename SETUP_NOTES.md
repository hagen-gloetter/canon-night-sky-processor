# Setup notes for Ubuntu 26.04 and macOS

## Ubuntu 26.04

```bash
chmod +x setup_ubuntu_26_04.sh
./setup_ubuntu_26_04.sh
```

## macOS

```bash
chmod +x setup_macos.sh
./setup_macos.sh
```

## Notes
- Ubuntu script uses `apt` and installs `python3`, `python3-pip`, `python3-venv`, `python3-dev`, `ffmpeg`, `libraw-dev`, `build-essential`, `pkg-config`.
- macOS script uses Homebrew and installs `python`, `ffmpeg`, `pkgconf`, `libraw`.
- Both scripts create a local `.venv` and install Python packages from `requirements.txt`.
