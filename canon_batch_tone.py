#!/usr/bin/env python3
"""
Batch processor for Canon CR2/JPEG images on Linux.

Default behavior:
- uses preset 1 if no preset is specified
- overwrites already generated JPEGs
- writes output to <input>/jpeg if --output is not set
- output naming: YYYY-mm-dd-HH-MM-SS-ImageName-ImageNumber.jpg
- copies EXIF/GPS metadata when possible, including from CR2
- can optionally build timelapse.mp4 via ffmpeg (H.264 / H.265)
- can optionally normalize frame brightness (deflicker)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, Optional, Tuple

import numpy as np
import piexif
from PIL import Image, ImageFilter

try:
    import rawpy  # type: ignore
except Exception:
    rawpy = None

try:
    import exifread  # type: ignore
except Exception:
    exifread = None

SUPPORTED_EXTS = {".cr2", ".jpg", ".jpeg"}
PRESET_FILES = {
    "1": "preset1_natural.json",
    "2": "preset2_astro_soft.json",
    "3": "preset3_punchy.json",
}


# ----------------------------- Logging / config -----------------------------

def setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


def load_config(script_dir: Path, preset: str, config_path: Optional[str]) -> Dict:
    if config_path:
        cfg_path = Path(config_path).expanduser().resolve()
    else:
        cfg_name = PRESET_FILES.get(str(preset), PRESET_FILES["1"])
        cfg_path = script_dir / cfg_name

    if not cfg_path.exists():
        raise FileNotFoundError(f"Config file not found: {cfg_path}")

    with cfg_path.open("r", encoding="utf-8") as f:
        cfg = json.load(f)

    required = [
        "name",
        "dark_sample_fraction",
        "channel_stat",
        "balance_target",
        "min_channel_scale",
        "max_channel_scale",
        "black_percentile",
        "white_percentile",
        "gamma",
        "jpeg_quality",
        "preserve_exif",
        "gradient_remove",
        "gradient_strength",
        "gradient_downscale_width",
        "gradient_blur_radius",
        "make_timelapse",
        "timelapse_filename",
        "video_codec",
        "video_fps",
        "video_crf",
        "video_preset",
        "deflicker",
        "deflicker_strength",
    ]
    missing = [k for k in required if k not in cfg]
    if missing:
        raise ValueError(f"Config missing required keys: {', '.join(missing)}")

    return cfg


# ------------------------------- File handling ------------------------------

def iter_input_files(input_dir: Path, recursive: bool, output_dir: Path) -> Iterable[Path]:
    output_dir_resolved = output_dir.resolve()

    if recursive:
        candidates = sorted(p for p in input_dir.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS)
    else:
        candidates = sorted(p for p in input_dir.iterdir() if p.is_file() and p.suffix.lower() in SUPPORTED_EXTS)

    for p in candidates:
        try:
            p.resolve().relative_to(output_dir_resolved)
            continue
        except ValueError:
            yield p


# ------------------------------- EXIF helpers --------------------------------

def _safe_str(x) -> str:
    return str(x).strip() if x is not None else ""


def _parse_exif_datetime(value: str) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip().replace("/", ":")
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


def _ratio_tuple(value) -> Optional[Tuple[int, int]]:
    try:
        return (int(value.num), int(value.den))
    except Exception:
        pass
    try:
        if isinstance(value, (tuple, list)) and len(value) == 2:
            return (int(value[0]), int(value[1]))
    except Exception:
        pass
    try:
        f = float(str(value))
        den = 10000
        num = int(round(f * den))
        return (num, den)
    except Exception:
        return None


def _dms_to_deg(values, ref: str) -> Optional[float]:
    try:
        d = float(values[0].num) / float(values[0].den)
        m = float(values[1].num) / float(values[1].den)
        s = float(values[2].num) / float(values[2].den)
        deg = d + m / 60.0 + s / 3600.0
        if ref in ("S", "W"):
            deg = -deg
        return deg
    except Exception:
        return None


def _deg_to_dms_rational(deg: float):
    deg_abs = abs(float(deg))
    d = int(deg_abs)
    m_float = (deg_abs - d) * 60.0
    m = int(m_float)
    s = round((m_float - m) * 60.0 * 10000)
    return ((d, 1), (m, 1), (int(s), 10000))


def build_exif_from_jpeg(pil_image: Image.Image) -> Tuple[Optional[bytes], Optional[datetime], Dict]:
    raw_exif = pil_image.info.get("exif")
    dt = None
    meta_info = {"source": "jpeg", "gps": False}

    if raw_exif:
        try:
            exif_dict = piexif.load(raw_exif)
            exif_ifd = exif_dict.get("Exif", {})
            zeroth_ifd = exif_dict.get("0th", {})
            gps_ifd = exif_dict.get("GPS", {})

            for tag in (piexif.ExifIFD.DateTimeOriginal, piexif.ExifIFD.DateTimeDigitized):
                if tag in exif_ifd:
                    val = exif_ifd[tag]
                    if isinstance(val, bytes):
                        val = val.decode(errors="ignore")
                    dt = _parse_exif_datetime(str(val))
                    if dt:
                        break
            if not dt and piexif.ImageIFD.DateTime in zeroth_ifd:
                val = zeroth_ifd[piexif.ImageIFD.DateTime]
                if isinstance(val, bytes):
                    val = val.decode(errors="ignore")
                dt = _parse_exif_datetime(str(val))

            meta_info["gps"] = bool(gps_ifd)
            return raw_exif, dt, meta_info
        except Exception:
            pass
    return raw_exif, dt, meta_info


def build_exif_from_cr2(path: Path) -> Tuple[Optional[bytes], Optional[datetime], Dict]:
    if exifread is None:
        return None, None, {"source": "cr2", "gps": False, "warning": "exifread not installed"}

    with path.open("rb") as f:
        tags = exifread.process_file(f, details=False)

    zeroth = {}
    exif = {}
    gps = {}
    meta_info = {"source": "cr2", "gps": False}
    dt = None

    mapping_0th = {
        "Image Make": piexif.ImageIFD.Make,
        "Image Model": piexif.ImageIFD.Model,
        "Image Software": piexif.ImageIFD.Software,
        "Image Orientation": piexif.ImageIFD.Orientation,
        "Image DateTime": piexif.ImageIFD.DateTime,
    }
    mapping_exif = {
        "EXIF DateTimeOriginal": piexif.ExifIFD.DateTimeOriginal,
        "EXIF DateTimeDigitized": piexif.ExifIFD.DateTimeDigitized,
        "EXIF LensModel": piexif.ExifIFD.LensModel,
        "EXIF ISOSpeedRatings": piexif.ExifIFD.ISOSpeedRatings,
    }

    for key, piexif_tag in mapping_0th.items():
        if key in tags:
            text = _safe_str(tags[key])
            if piexif_tag == piexif.ImageIFD.Orientation:
                try:
                    zeroth[piexif_tag] = int(text)
                except Exception:
                    pass
            else:
                zeroth[piexif_tag] = text.encode("utf-8", errors="ignore")

    for key, piexif_tag in mapping_exif.items():
        if key in tags:
            if piexif_tag == piexif.ExifIFD.ISOSpeedRatings:
                try:
                    exif[piexif_tag] = int(str(tags[key]))
                except Exception:
                    pass
            else:
                exif[piexif_tag] = _safe_str(tags[key]).encode("utf-8", errors="ignore")

    rational_map = {
        "EXIF ExposureTime": piexif.ExifIFD.ExposureTime,
        "EXIF FNumber": piexif.ExifIFD.FNumber,
        "EXIF FocalLength": piexif.ExifIFD.FocalLength,
    }
    for key, piexif_tag in rational_map.items():
        if key in tags:
            rat = _ratio_tuple(tags[key].values[0] if getattr(tags[key], 'values', None) else tags[key])
            if rat:
                exif[piexif_tag] = rat

    for key in ("EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"):
        if key in tags:
            dt = _parse_exif_datetime(_safe_str(tags[key]))
            if dt:
                break

    lat_tag = tags.get("GPS GPSLatitude")
    lat_ref_tag = tags.get("GPS GPSLatitudeRef")
    lon_tag = tags.get("GPS GPSLongitude")
    lon_ref_tag = tags.get("GPS GPSLongitudeRef")
    alt_tag = tags.get("GPS GPSAltitude")

    if lat_tag and lat_ref_tag and lon_tag and lon_ref_tag:
        lat_ref = _safe_str(lat_ref_tag)
        lon_ref = _safe_str(lon_ref_tag)
        gps[piexif.GPSIFD.GPSLatitudeRef] = lat_ref.encode("ascii", errors="ignore")
        gps[piexif.GPSIFD.GPSLongitudeRef] = lon_ref.encode("ascii", errors="ignore")
        try:
            gps[piexif.GPSIFD.GPSLatitude] = tuple((int(v.num), int(v.den)) for v in lat_tag.values)
            gps[piexif.GPSIFD.GPSLongitude] = tuple((int(v.num), int(v.den)) for v in lon_tag.values)
            meta_info["gps"] = True
        except Exception:
            lat_deg = _dms_to_deg(lat_tag.values, lat_ref)
            lon_deg = _dms_to_deg(lon_tag.values, lon_ref)
            if lat_deg is not None and lon_deg is not None:
                gps[piexif.GPSIFD.GPSLatitude] = _deg_to_dms_rational(lat_deg)
                gps[piexif.GPSIFD.GPSLongitude] = _deg_to_dms_rational(lon_deg)
                meta_info["gps"] = True

    if alt_tag:
        try:
            alt = alt_tag.values[0] if getattr(alt_tag, 'values', None) else alt_tag
            rat = _ratio_tuple(alt)
            if rat:
                gps[piexif.GPSIFD.GPSAltitude] = rat
        except Exception:
            pass

    exif_dict = {"0th": zeroth, "Exif": exif, "GPS": gps, "1st": {}, "thumbnail": None}
    raw_exif = piexif.dump(exif_dict)
    return raw_exif, dt, meta_info


def get_file_datetime_and_exif(path: Path, pil_image: Optional[Image.Image] = None) -> Tuple[Optional[datetime], Optional[bytes], Dict]:
    ext = path.suffix.lower()
    if ext == ".cr2":
        exif_bytes, dt, meta_info = build_exif_from_cr2(path)
    else:
        if pil_image is None:
            with Image.open(path) as im:
                exif_bytes, dt, meta_info = build_exif_from_jpeg(im)
        else:
            exif_bytes, dt, meta_info = build_exif_from_jpeg(pil_image)

    if dt is None:
        try:
            dt = datetime.fromtimestamp(path.stat().st_mtime)
            meta_info["datetime_fallback"] = "mtime"
        except Exception:
            dt = None
    return dt, exif_bytes, meta_info


# --------------------------- Filename generation ----------------------------

def sanitize_part(text: str) -> str:
    text = re.sub(r"\s+", "-", text.strip())
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text)
    text = re.sub(r"-+", "-", text).strip("-._")
    return text or "image"


def extract_image_number(stem: str) -> str:
    m = re.search(r"(\d+)$", stem)
    if m:
        return m.group(1)
    return "0000"


def build_output_filename(path: Path, dt: Optional[datetime]) -> str:
    stem = sanitize_part(path.stem)
    image_number = extract_image_number(path.stem)
    timestamp = (dt or datetime.fromtimestamp(path.stat().st_mtime)).strftime("%Y-%m-%d-%H-%M-%S")
    return f"{timestamp}-{stem}-{image_number}.jpg"


# ------------------------------- Image loading -------------------------------

def read_image(path: Path) -> Tuple[np.ndarray, Optional[bytes], Optional[datetime], Dict]:
    ext = path.suffix.lower()

    if ext == ".cr2":
        if rawpy is None:
            raise RuntimeError("rawpy is not installed. Install it to process .CR2 files.")

        with rawpy.imread(str(path)) as raw:
            rgb16 = raw.postprocess(
                use_camera_wb=True,
                no_auto_bright=True,
                output_color=rawpy.ColorSpace.sRGB,
                output_bps=16,
                gamma=(1.0, 1.0),
                bright=1.0,
                user_flip=0,
                demosaic_algorithm=rawpy.DemosaicAlgorithm.AHD,
            )
        img = rgb16.astype(np.float32) / 65535.0
        dt, exif, meta_info = get_file_datetime_and_exif(path)
        return img, exif, dt, meta_info

    with Image.open(path) as im:
        exif = im.info.get("exif")
        rgb = im.convert("RGB")
        dt, exif2, meta_info = get_file_datetime_and_exif(path, pil_image=im)
        arr = np.asarray(rgb).astype(np.float32) / 255.0
    return arr, (exif2 or exif), dt, meta_info


# ------------------------------ Image processing -----------------------------

def compute_channel_stat(pixels: np.ndarray, mode: str) -> np.ndarray:
    if mode == "mean":
        return np.mean(pixels, axis=0)
    if mode == "median":
        return np.median(pixels, axis=0)
    raise ValueError(f"Unsupported channel_stat: {mode}")


def estimate_background_brightness(img: np.ndarray, dark_sample_fraction: float) -> float:
    lum = 0.2126 * img[:, :, 0] + 0.7152 * img[:, :, 1] + 0.0722 * img[:, :, 2]
    dark_fraction = min(max(float(dark_sample_fraction), 0.01), 0.90)
    cutoff = np.quantile(lum, dark_fraction)
    mask = lum <= cutoff
    if int(mask.sum()) < 1000:
        mask = lum <= np.quantile(lum, 0.35)
    return float(np.median(lum[mask]))


def gradient_remove(img: np.ndarray, cfg: Dict) -> Tuple[np.ndarray, Dict]:
    if not bool(cfg.get("gradient_remove", False)):
        return img, {"enabled": False}

    strength = float(cfg.get("gradient_strength", 0.5))
    strength = min(max(strength, 0.0), 1.0)
    downscale_width = int(cfg.get("gradient_downscale_width", 256))
    blur_radius = float(cfg.get("gradient_blur_radius", 16))

    h, w, _ = img.shape
    if w <= 0 or h <= 0:
        return img, {"enabled": False, "reason": "invalid_shape"}

    scale = min(1.0, downscale_width / float(w))
    ds_w = max(32, int(round(w * scale)))
    ds_h = max(32, int(round(h * scale)))

    pil = Image.fromarray(np.clip(np.round(img * 255.0), 0, 255).astype(np.uint8), mode="RGB")
    small = pil.resize((ds_w, ds_h), Image.Resampling.BILINEAR)
    bg_small = small.filter(ImageFilter.GaussianBlur(radius=blur_radius))
    bg = bg_small.resize((w, h), Image.Resampling.BILINEAR)

    bg_arr = np.asarray(bg).astype(np.float32) / 255.0
    lum = 0.2126 * img[:, :, 0] + 0.7152 * img[:, :, 1] + 0.0722 * img[:, :, 2]
    dark_fraction = min(max(float(cfg.get("dark_sample_fraction", 0.25)), 0.01), 0.90)
    cutoff = np.quantile(lum, dark_fraction)
    dark_mask = lum <= cutoff
    if int(dark_mask.sum()) < 1000:
        dark_mask = lum <= np.quantile(lum, 0.35)

    target_bg = np.median(img[dark_mask], axis=0).astype(np.float32)
    corrected = img - strength * (bg_arr - target_bg.reshape((1, 1, 3)))
    corrected = np.clip(corrected, 0.0, 1.0)

    return corrected, {
        "enabled": True,
        "strength": strength,
        "downscale": [ds_w, ds_h],
        "blur_radius": blur_radius,
    }


def background_neutralize(img: np.ndarray, cfg: Dict) -> Tuple[np.ndarray, Dict]:
    lum = 0.2126 * img[:, :, 0] + 0.7152 * img[:, :, 1] + 0.0722 * img[:, :, 2]

    dark_fraction = float(cfg["dark_sample_fraction"])
    dark_fraction = min(max(dark_fraction, 0.01), 0.90)
    cutoff = np.quantile(lum, dark_fraction)
    mask = lum <= cutoff

    if int(mask.sum()) < 1000:
        mask = lum <= np.quantile(lum, 0.35)

    dark_pixels = img[mask]
    stats = compute_channel_stat(dark_pixels, cfg["channel_stat"]).astype(np.float32)
    stats = np.clip(stats, 1e-6, None)

    if cfg["balance_target"] == "median":
        target = float(np.median(stats))
    elif cfg["balance_target"] == "mean":
        target = float(np.mean(stats))
    else:
        raise ValueError(f"Unsupported balance_target: {cfg['balance_target']}")

    scales = target / stats
    scales = np.clip(scales, float(cfg["min_channel_scale"]), float(cfg["max_channel_scale"]))

    out = img * scales.reshape((1, 1, 3))
    out = np.clip(out, 0.0, 1.0)

    debug = {
        "background_cutoff_luma": float(cutoff),
        "dark_pixel_count": int(mask.sum()),
        "channel_stats": [float(x) for x in stats],
        "channel_scales": [float(x) for x in scales],
    }
    return out, debug


def stretch_tonality(img: np.ndarray, cfg: Dict) -> Tuple[np.ndarray, Dict]:
    lum = 0.2126 * img[:, :, 0] + 0.7152 * img[:, :, 1] + 0.0722 * img[:, :, 2]

    black_pct = float(cfg["black_percentile"]) / 100.0
    white_pct = float(cfg["white_percentile"]) / 100.0
    black_pct = min(max(black_pct, 0.0), 0.49)
    white_pct = min(max(white_pct, 0.50), 1.0)

    low = float(np.quantile(lum, black_pct))
    high = float(np.quantile(lum, white_pct))

    if not np.isfinite(low) or not np.isfinite(high) or high <= low:
        low = float(np.min(lum))
        high = float(np.max(lum)) if float(np.max(lum)) > low else low + 1e-6

    out = (img - low) / (high - low)
    out = np.clip(out, 0.0, 1.0)

    gamma = max(float(cfg["gamma"]), 0.01)
    out = np.power(out, 1.0 / gamma)
    out = np.clip(out, 0.0, 1.0)

    debug = {
        "low_luma": low,
        "high_luma": high,
        "gamma": gamma,
    }
    return out, debug


def apply_deflicker(img: np.ndarray, cfg: Dict, target_brightness: Optional[float]) -> Tuple[np.ndarray, Dict]:
    if not bool(cfg.get("deflicker", False)) or target_brightness is None:
        return img, {"enabled": False}

    current = estimate_background_brightness(img, float(cfg.get("dark_sample_fraction", 0.25)))
    if current <= 1e-8:
        return img, {"enabled": False, "reason": "zero_current"}

    strength = min(max(float(cfg.get("deflicker_strength", 1.0)), 0.0), 1.0)
    full_scale = target_brightness / current
    applied_scale = 1.0 + (full_scale - 1.0) * strength
    out = np.clip(img * applied_scale, 0.0, 1.0)
    return out, {
        "enabled": True,
        "current": current,
        "target": target_brightness,
        "full_scale": full_scale,
        "applied_scale": applied_scale,
        "strength": strength,
    }


def prepare_image(path: Path, cfg: Dict) -> Tuple[np.ndarray, Optional[bytes], Optional[datetime], Dict, Dict]:
    img, exif, dt, meta_info = read_image(path)
    img, debug_grad = gradient_remove(img, cfg)
    img, debug_bg = background_neutralize(img, cfg)
    return img, exif, dt, meta_info, {"gradient": debug_grad, "background": debug_bg}


def prescan_deflicker_target(files: Iterable[Path], cfg: Dict) -> Optional[float]:
    if not bool(cfg.get("deflicker", False)):
        return None

    values = []
    for idx, path in enumerate(files, start=1):
        try:
            img, _, _, _, _ = prepare_image(path, cfg)
            img_stretched, _ = stretch_tonality(img, cfg)
            brightness = estimate_background_brightness(img_stretched, float(cfg.get("dark_sample_fraction", 0.25)))
            values.append(brightness)
            logging.info("Deflicker scan %d: %s -> %.6f", idx, path.name, brightness)
        except Exception as e:
            logging.warning("Deflicker scan failed for %s: %s", path.name, e)

    if not values:
        logging.warning("Deflicker enabled, but no reference brightness values could be computed.")
        return None

    target = float(np.median(np.asarray(values, dtype=np.float32)))
    logging.info("Deflicker reference brightness: %.6f (median of %d frames)", target, len(values))
    return target


# --------------------------------- Saving -----------------------------------

def save_jpeg(arr: np.ndarray, out_path: Path, quality: int, exif: Optional[bytes]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    arr8 = np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8)
    img = Image.fromarray(arr8, mode="RGB")
    save_kwargs = {
        "format": "JPEG",
        "quality": int(quality),
        "subsampling": 0,
        "optimize": True,
    }
    if exif:
        save_kwargs["exif"] = exif
    img.save(out_path, **save_kwargs)


# -------------------------------- Timelapse ---------------------------------

def ffmpeg_exists() -> bool:
    return shutil.which("ffmpeg") is not None


def build_timelapse(output_dir: Path, cfg: Dict) -> bool:
    if not bool(cfg.get("make_timelapse", False)):
        return True

    if not ffmpeg_exists():
        logging.error("ffmpeg not found in PATH. Install ffmpeg to create timelapse.mp4.")
        return False

    codec = str(cfg.get("video_codec", "h264")).lower()
    fps = int(cfg.get("video_fps", 24))
    crf = int(cfg.get("video_crf", 20))
    preset = str(cfg.get("video_preset", "medium"))
    filename = str(cfg.get("timelapse_filename", "timelapse.mp4"))
    out_path = output_dir / filename

    jpg_files = sorted(p for p in output_dir.iterdir() if p.is_file() and p.suffix.lower() == ".jpg")
    if not jpg_files:
        logging.error("No JPEG files found in output directory for timelapse generation: %s", output_dir)
        return False

    codec_map = {
        "h264": "libx264",
        "h265": "libx265",
        "hevc": "libx265",
    }
    ff_codec = codec_map.get(codec)
    if ff_codec is None:
        logging.error("Unsupported video codec: %s (use h264 or h265)", codec)
        return False

    with tempfile.TemporaryDirectory(prefix="canon_timelapse_") as tmpdir_name:
        tmpdir = Path(tmpdir_name)
        for idx, src in enumerate(jpg_files, start=1):
            link_name = tmpdir / f"frame_{idx:06d}.jpg"
            try:
                os.symlink(src, link_name)
            except Exception:
                shutil.copy2(src, link_name)

        cmd = [
            "ffmpeg",
            "-y",
            "-framerate", str(fps),
            "-i", str(tmpdir / "frame_%06d.jpg"),
            "-c:v", ff_codec,
            "-preset", preset,
            "-crf", str(crf),
            "-pix_fmt", "yuv420p",
        ]

        # Improves compatibility for H.264 playback
        if ff_codec == "libx264":
            cmd += ["-movflags", "+faststart"]

        cmd.append(str(out_path))

        logging.info("Creating timelapse: %s", out_path)
        logging.debug("ffmpeg command: %s", " ".join(cmd))
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            logging.error("ffmpeg failed with exit code %s", result.returncode)
            if result.stderr:
                logging.error(result.stderr.strip())
            return False

    logging.info("Timelapse created: %s", out_path)
    return True


# --------------------------------- Pipeline ---------------------------------

def process_file(path: Path, output_dir: Path, cfg: Dict, target_brightness: Optional[float]) -> Optional[Path]:
    try:
        img, exif, dt, meta_info, debug_stage1 = prepare_image(path, cfg)
        img, debug_tone = stretch_tonality(img, cfg)
        img, debug_deflicker = apply_deflicker(img, cfg, target_brightness)
        if not bool(cfg.get("preserve_exif", True)):
            exif = None
        out_name = build_output_filename(path, dt)
        out_path = output_dir / out_name
        save_jpeg(img, out_path, int(cfg["jpeg_quality"]), exif)
        logging.info(
            "OK: %s -> %s | grad=%s scales=%s deflicker=%s dt=%s gps=%s",
            path.name,
            out_path.name,
            debug_stage1["gradient"].get("enabled"),
            [round(x, 3) for x in debug_stage1["background"].get("channel_scales", [])],
            round(debug_deflicker.get("applied_scale", 1.0), 3) if debug_deflicker.get("enabled") else False,
            dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "n/a",
            meta_info.get("gps", False),
        )
        logging.debug(
            "Details: grad=%s tone=%s deflicker=%s exif_source=%s",
            debug_stage1["gradient"],
            debug_tone,
            debug_deflicker,
            meta_info.get("source", "unknown"),
        )
        return out_path
    except Exception as e:
        logging.error("FAIL: %s | %s", path, e)
        return None


# ----------------------------------- CLI ------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Batch process Canon CR2/JPEG images, export corrected JPEGs, and optionally build an MP4 timelapse."
    )
    parser.add_argument("input", help="Input directory containing CR2/JPG/JPEG files")
    parser.add_argument(
        "--output",
        help="Output directory. Default: <input>/jpeg",
        default=None,
    )
    parser.add_argument(
        "--preset",
        choices=["1", "2", "3"],
        default="1",
        help="Select one of the bundled config files (default: 1)",
    )
    parser.add_argument(
        "--config",
        help="Path to a custom JSON config file. If set, --preset is ignored.",
        default=None,
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Process subdirectories recursively",
    )
    parser.add_argument(
        "--gradient-remove",
        action="store_true",
        help="Force-enable gradient removal (overrides JSON)",
    )
    parser.add_argument(
        "--no-gradient-remove",
        action="store_true",
        help="Disable gradient removal (overrides JSON)",
    )
    parser.add_argument(
        "--make-mp4",
        action="store_true",
        help="Create timelapse.mp4 via ffmpeg after JPEG export (overrides JSON)",
    )
    parser.add_argument(
        "--no-make-mp4",
        action="store_true",
        help="Disable MP4 creation (overrides JSON)",
    )
    parser.add_argument(
        "--video-codec",
        choices=["h264", "h265"],
        default=None,
        help="Video codec for timelapse.mp4 (overrides JSON)",
    )
    parser.add_argument(
        "--fps",
        type=int,
        default=None,
        help="Frames per second for MP4 output (overrides JSON)",
    )
    parser.add_argument(
        "--timelapse-name",
        default=None,
        help="Output filename for MP4 (overrides JSON). Default: timelapse.mp4",
    )
    parser.add_argument(
        "--deflicker",
        action="store_true",
        help="Force-enable brightness normalization / deflicker (overrides JSON)",
    )
    parser.add_argument(
        "--no-deflicker",
        action="store_true",
        help="Disable brightness normalization / deflicker (overrides JSON)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose logging",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.verbose)

    script_dir = Path(__file__).expanduser().resolve().parent
    input_dir = Path(args.input).expanduser().resolve()
    if not input_dir.exists() or not input_dir.is_dir():
        logging.error("Input directory does not exist or is not a directory: %s", input_dir)
        return 2

    output_dir = Path(args.output).expanduser().resolve() if args.output else (input_dir / "jpeg")
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        cfg = load_config(script_dir, args.preset, args.config)
    except Exception as e:
        logging.error("Failed to load config: %s", e)
        return 2

    if args.gradient_remove:
        cfg["gradient_remove"] = True
    if args.no_gradient_remove:
        cfg["gradient_remove"] = False
    if args.make_mp4:
        cfg["make_timelapse"] = True
    if args.no_make_mp4:
        cfg["make_timelapse"] = False
    if args.video_codec:
        cfg["video_codec"] = args.video_codec
    if args.fps is not None:
        cfg["video_fps"] = args.fps
    if args.timelapse_name:
        cfg["timelapse_filename"] = args.timelapse_name
    if args.deflicker:
        cfg["deflicker"] = True
    if args.no_deflicker:
        cfg["deflicker"] = False

    files = list(iter_input_files(input_dir, args.recursive, output_dir))
    if not files:
        logging.warning("No supported files found in %s", input_dir)
        return 0

    logging.info("Using config: %s", cfg.get("name", "(unnamed)"))
    logging.info("Input files found: %d", len(files))
    logging.info("Output directory: %s", output_dir)
    logging.info("Existing JPEGs in output will be overwritten.")
    logging.info(
        "Options | gradient_remove=%s deflicker=%s make_timelapse=%s codec=%s fps=%s",
        cfg.get("gradient_remove"), cfg.get("deflicker"), cfg.get("make_timelapse"), cfg.get("video_codec"), cfg.get("video_fps")
    )

    target_brightness = prescan_deflicker_target(files, cfg)

    ok_count = 0
    fail_count = 0
    output_paths = []
    for path in files:
        out_path = process_file(path, output_dir, cfg, target_brightness)
        ok = out_path is not None
        ok_count += int(ok)
        fail_count += int(not ok)
        if out_path is not None:
            output_paths.append(out_path)

    timelapse_ok = True
    if ok_count > 0 and bool(cfg.get("make_timelapse", False)):
        timelapse_ok = build_timelapse(output_dir, cfg)

    logging.info("Done. Success: %d | Failed: %d | Timelapse: %s", ok_count, fail_count, timelapse_ok)
    return 0 if fail_count == 0 and timelapse_ok else 1


if __name__ == "__main__":
    sys.exit(main())
