# canon-night-sky-processor

Lightweight Python batch processor for Canon night-sky images (`CR2`, `JPG`, `JPEG`) on Linux.

The script reads images from a directory, neutralizes warm background color cast, optionally removes large-scale light-pollution gradients, optionally normalizes frame brightness (deflicker), copies EXIF/GPS metadata when possible, exports the results as JPEG files, and can build a `timelapse.mp4` via `ffmpeg`.

## Features

- supports `CR2`, `JPG`, `JPEG`
- designed for night-sky images
- background color neutralization
- optional gradient removal
- black point / white point correction
- optional frame-to-frame brightness normalization (**deflicker**)
- preset-based configuration via JSON files
- batch processing
- optional recursive traversal of subdirectories
- existing generated JPEGs are overwritten by default
- optional MP4 timelapse generation via `ffmpeg`
- video codec selectable: **H.264** or **H.265**
- output filename format:

```text
YYYY-mm-dd-HH-MM-SS-ImageName-ImageNumber.jpg
```

Example:

```text
2026-06-20-23-14-05-IMG_1234-1234.jpg
```

## Repository layout

```text
canon-night-sky-processor/
├── README.md
├── LICENSE
├── .gitignore
├── requirements.txt
├── canon_batch_tone.py
├── preset1_natural.json
├── preset2_astro_soft.json
└── preset3_punchy.json
```

## Installation

### Python dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### ffmpeg

`ffmpeg` must be installed separately and available in `PATH` if you want MP4 output.

Example on Debian/Ubuntu:

```bash
sudo apt install ffmpeg
```

## Usage

### Default (Preset 1)

```bash
python3 canon_batch_tone.py /path/to/input
```

### Your preferred mode: Preset 2

```bash
python3 canon_batch_tone.py /path/to/input --preset 2
```

### Preset 2 + MP4 + H.264 + 24 fps + deflicker

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --make-mp4 --video-codec h264 --fps 24 --deflicker
```

### Preset 2 + MP4 + H.265 + 24 fps + deflicker

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --make-mp4 --video-codec h265 --fps 24 --deflicker
```

### Recursive processing

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --recursive
```

### Force gradient removal via CLI

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --gradient-remove
```

### Disable gradient removal via CLI

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --no-gradient-remove
```

### Disable deflicker via CLI

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --no-deflicker
```

### Custom output directory

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --output /path/to/output
```

### Custom MP4 filename

```bash
python3 canon_batch_tone.py /path/to/input --preset 2 --make-mp4 --timelapse-name timelapse.mp4
```

## EXIF / GPS

- JPEG input: EXIF is preserved if present.
- CR2 input: the script tries to transfer common EXIF metadata and GPS tags into the output JPEG.
- If no EXIF date exists, the script falls back to file modification time for the output filename.

Currently copied for CR2 when available:
- capture date/time
- camera make/model
- ISO
- exposure time
- f-number
- focal length
- lens model
- GPS latitude/longitude/altitude

## Timelapse options in JSON presets

Each preset can control MP4 generation and brightness normalization:

- `make_timelapse`
- `timelapse_filename`
- `video_codec`
- `video_fps`
- `video_crf`
- `video_preset`
- `deflicker`
- `deflicker_strength`

## Notes on deflicker

The integrated deflicker uses a batch prescan:

1. all frames are analyzed first
2. a reference brightness is calculated from the median background luminance
3. each processed frame is scaled toward that target brightness

This gives smoother timelapse brightness without changing your capture data.

## Notes on gradient removal

Gradient removal is low-frequency background correction intended for light pollution and broad sky glow.
It is controlled via JSON and can be overridden via CLI.

## License

MIT License
