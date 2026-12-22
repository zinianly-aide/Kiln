"""Local read-only print evidence review; never sends printer commands."""

from __future__ import annotations

import base64
import bisect
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

import numpy as np
from PIL import Image, UnidentifiedImageError

from kiln import run_program
from kiln.i7_gcode_audit import _seconds
from kiln.i7_local import input_file, workspace

_SIZE = (160, 90)
_MAX_FRAMES = 120
_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_DEFAULT_ROI = (0.05, 0.04, 0.95, 0.47)


def _roi_bounds(roi):
    rect = _DEFAULT_ROI if roi is None else roi
    if len(rect) != 4 or not all(math.isfinite(v) and 0 <= v <= 1 for v in rect):
        raise ValueError("ROI must be four normalized coordinates from 0 to 1")
    a, b, c, d = rect
    if c - a < 0.1 or d - b < 0.1:
        raise ValueError("ROI must cover at least 10% of width and height")
    return int(a * _SIZE[0]), int(b * _SIZE[1]), int(c * _SIZE[0]), int(d * _SIZE[1])


def _decode(data):
    if not data or len(data) > _MAX_IMAGE_BYTES:
        raise ValueError("Image must be between 1 byte and 8 MB")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("JPEG", "PNG") or im.width * im.height > 20_000_000:
                raise ValueError("Expected JPEG/PNG of at most 20 megapixels")
            return np.asarray(im.convert("L").resize(_SIZE, Image.Resampling.BILINEAR), dtype=np.float32)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ValueError("Image could not be decoded") from exc


def _measure(image, box):
    x0, y0, x1, y1 = box
    pixels = image[y0:y1, x0:x1]
    p10, p90 = np.percentile(pixels, [10, 90])
    return pixels, {
        "median": round(float(np.median(pixels)), 2),
        "contrast": round(float(p90 - p10), 2),
        "dark_fraction": round(float(np.mean(pixels < 35)), 3),
        "bright_fraction": round(float(np.mean(pixels > 245)), 3),
    }


def _delta(a, b):
    delta = b - a
    delta -= np.median(delta)
    return float(np.mean(np.abs(delta) > 24))


def _quality(m):
    result = []
    if m["dark_fraction"] > 0.85 or m["bright_fraction"] > 0.85:
        result.append("mostly_dark_or_overexposed")
    if m["contrast"] < 15:
        result.append("low_contrast")
    return result


def timeline(path: Path) -> dict:
    """Index layer changes and slicer M73 percentages, without executing G-code."""
    markers = []
    layers = []
    current = 0
    total = None
    with path.open("rb") as stream:
        while True:
            byte = stream.tell()
            line = stream.readline(2 * 1024 * 1024 + 1)
            if not line:
                break
            if len(line) > 2 * 1024 * 1024:
                raise ValueError("G-code line too large")
            line = line.strip()
            if line in (b";LAYER_CHANGE", b";CHANGE_LAYER"):
                current += 1
                layers.append((byte, current))
            elif match := re.match(rb";LAYER:(\d+)\s*$", line):
                current = int(match.group(1)) + 1
                layers.append((byte, current))
            elif line.startswith(b";") and b"estimated printing time (normal mode)" in line:
                total = _seconds(line.partition(b"=")[2].decode("ascii", errors="ignore"))
            elif re.match(rb"M73(?:\s|$)", line, re.I):
                match = re.search(rb"(?:^|\s)P(\d+(?:\.\d+)?)(?:\s|$)", line.partition(b";")[0], re.I)
                if match:
                    p = float(match.group(1))
                    if 0 <= p <= 100 and (not markers or p >= markers[-1][0]):
                        markers.append((p, current, byte))
            if len(markers) > 100_000 or len(layers) > 100_000:
                raise ValueError("G-code timeline index exceeds limits")
    return {"markers": markers, "layers": layers, "estimated_seconds": total, "file_bytes": path.stat().st_size}


def _time_candidate(index, seconds):
    total = index["estimated_seconds"]
    marks = index["markers"]
    if not total or not marks or not 0 <= seconds <= total:
        return {"mapping": "unavailable", "reason": "Outside estimated job duration or missing M73 markers"}
    percent = 100 * seconds / total
    ps = [m[0] for m in marks]
    a = max(0, bisect.bisect_left(ps, max(0, percent - 1)) - 1)
    b = min(bisect.bisect_right(ps, min(100, percent + 1)), len(marks) - 1)
    if percent < ps[0] or percent > ps[-1]:
        return {"mapping": "unavailable", "reason": "No bracketing M73 percentages"}
    selected = marks[a : b + 1]
    return {
        "mapping": "estimated_m73_percent",
        "approx_slicer_percent": round(percent, 2),
        "candidate_layer_range": [min(m[1] for m in selected), max(m[1] for m in selected)],
        "marker_percent_range": [selected[0][0], selected[-1][0]],
        "note": "Slicer estimate only; pauses, warm-up and overrides can shift the actual layer.",
    }


def lookup(
    file: str,
    elapsed_seconds: float | None = None,
    file_position: int | None = None,
    reported_file_size: int | None = None,
    same_gcode_confirmed: bool = False,
) -> dict:
    index = timeline(input_file(file, {".gcode"}))
    if (elapsed_seconds is None) == (file_position is None):
        raise ValueError("Select exactly one of elapsed_seconds or file_position")
    info = {
        "estimated_seconds": index["estimated_seconds"],
        "layer_markers": len(index["layers"]),
        "progress_markers": len(index["markers"]),
        "file_bytes": index["file_bytes"],
    }
    if file_position is not None:
        if not same_gcode_confirmed or reported_file_size != index["file_bytes"]:
            raise ValueError("Byte mapping requires confirmation of same G-code and matching reported file size")
        if not 0 <= file_position <= index["file_bytes"]:
            raise ValueError("File position outside G-code")
        i = bisect.bisect_right([x[0] for x in index["layers"]], file_position) - 1
        info.update(
            mapping="reported_file_position",
            candidate_layer=index["layers"][i][1] if i >= 0 else 0,
            note="Parser position, not proof of completed extrusion; verify file identity independently.",
        )
    else:
        if elapsed_seconds is None or not math.isfinite(elapsed_seconds) or elapsed_seconds < 0:
            raise ValueError("Invalid elapsed time")
        info.update(_time_candidate(index, elapsed_seconds))
    return info


def _video_frames(name: str, stride: int):
    path = input_file(name, {".mp4", ".mov", ".mkv"})
    exe = shutil.which("ffmpeg")
    if not exe:
        raise ValueError("Install FFmpeg to review local timelapse video")
    select = f"select=not(mod(n\\,{stride})),scale=160:90,format=gray"
    command = [
        exe,
        "-nostdin",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-i",
        str(path),
        "-map",
        "0:v:0",
        "-vf",
        select,
        "-fps_mode",
        "vfr",
        "-frames:v",
        str(_MAX_FRAMES + 1),
        "-an",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "gray",
        "pipe:1",
    ]
    result = run_program.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    if result.returncode:
        raise ValueError("FFmpeg could not decode local video")
    size = _SIZE[0] * _SIZE[1]
    if not result.stdout or len(result.stdout) % size:
        raise ValueError("No complete video frames decoded")
    frames = np.frombuffer(result.stdout, dtype=np.uint8).reshape(-1, _SIZE[1], _SIZE[0])
    return [f.astype(np.float32) for f in frames[:_MAX_FRAMES]], len(frames) > _MAX_FRAMES


def review(
    files: list[str],
    capture_interval_seconds: float,
    first_elapsed_seconds: float = 0,
    video_stride: int = 1,
    roi: list[float] | None = None,
    gcode: str | None = None,
    capture_elapsed_seconds: list[float] | None = None,
) -> dict:
    """Review chronological stills or one local video; real capture interval is mandatory."""
    box = _roi_bounds(roi)
    if not 1 <= len(files) <= _MAX_FRAMES or not 1 <= video_stride <= 1000:
        raise ValueError("Use 1-120 input files and video stride 1-1000")
    if not all(math.isfinite(v) for v in (capture_interval_seconds, first_elapsed_seconds)) or not (
        0 < capture_interval_seconds <= 86400 and 0 <= first_elapsed_seconds <= 31 * 86400
    ):
        raise ValueError("Provide a positive real capture interval and elapsed offset")
    is_video = len(files) == 1 and Path(files[0]).suffix.lower() in {".mp4", ".mov", ".mkv"}
    if capture_elapsed_seconds is not None and (
        is_video
        or len(capture_elapsed_seconds) != len(files)
        or not all(math.isfinite(v) and 0 <= v <= 31 * 86400 for v in capture_elapsed_seconds)
        or any(a >= b for a, b in pairwise(capture_elapsed_seconds))
    ):
        raise ValueError("Explicit elapsed times require strictly increasing values for each still")
    if is_video:
        images, truncated = _video_frames(files[0], video_stride)
        step = video_stride
    else:
        if video_stride != 1:
            raise ValueError("video_stride applies only to video")
        images = []
        for file in files:
            path = input_file(file, {".jpg", ".jpeg", ".png"})
            if path.stat().st_size > _MAX_IMAGE_BYTES:
                raise ValueError("Image exceeds 8 MB")
            images.append(_decode(path.read_bytes()))
        truncated = False
        step = 1
    index = timeline(input_file(gcode, {".gcode"})) if gcode else None
    rows = []
    candidates = []
    pixels = []
    for i, image in enumerate(images):
        p, m = _measure(image, box)
        pixels.append(p)
        dt = (
            capture_elapsed_seconds[i]
            if capture_elapsed_seconds is not None
            else first_elapsed_seconds + i * step * capture_interval_seconds
        )
        q = _quality(m)
        delta = _delta(pixels[i - 1], p) if i else 0.0
        row = {
            "frame_index": i * step,
            "elapsed_seconds": round(dt, 3),
            "quality_flags": q,
            "changed_fraction": round(delta, 3),
            **m,
        }
        rows.append(row)
        if i >= 2 and not any(rows[j]["quality_flags"] for j in (i - 2, i - 1, i)):
            before = pixels[i - 2]
            if _delta(before, pixels[i - 1]) >= 0.15 and _delta(before, p) >= 0.15:
                event = {
                    "kind": "persistent_scene_change",
                    "before_frame_index": rows[i - 2]["frame_index"],
                    "first_changed_frame_index": rows[i - 1]["frame_index"],
                    "persistence_frame_index": row["frame_index"],
                    "first_observed_interval_seconds": [rows[i - 2]["elapsed_seconds"], rows[i - 1]["elapsed_seconds"]],
                    "confirmed_at_elapsed_seconds": row["elapsed_seconds"],
                    "note": "Review frames: normal model growth, toolhead/bed motion, camera movement or lighting can also cause this signal.",
                }
                if index:
                    event["candidate_gcode_start"] = _time_candidate(index, rows[i - 2]["elapsed_seconds"])
                    event["candidate_gcode_end"] = _time_candidate(index, rows[i - 1]["elapsed_seconds"])
                candidates.append(event)
    return {
        "frames_reviewed": len(rows),
        "truncated": truncated,
        "input_kind": "video" if is_video else "chronological_stills",
        "clock_source": "recorded_elapsed_seconds"
        if capture_elapsed_seconds is not None
        else "constant_capture_interval",
        "frames": rows,
        "candidate_events": candidates,
        "quality_flag_count": sum(bool(r["quality_flags"]) for r in rows),
        "verdict": "review" if candidates or any(r["quality_flags"] for r in rows) else "no_signal_detected",
        "limitations": [
            "Heuristic scene changes, not defect classification or evidence of a safe print.",
            "Interval must be real time between original frames, not video playback; irregular or missing captures require explicit per-still elapsed times.",
            "Cannot identify completed parts or decide safe restart/resume from images.",
            "No printer commands sent. Physical supervision remains necessary.",
        ],
    }


def snapshot(roi: list[float] | None = None) -> dict:
    """Read one frame using an operator-configured trusted local capture script."""
    box = _roi_bounds(roi)
    raw = os.environ.get("KILN_I7_SNAPSHOT_SCRIPT")
    if not raw:
        raise ValueError("Configure KILN_I7_SNAPSHOT_SCRIPT to an operator-reviewed local read-only capture script")
    script = Path(raw).expanduser().resolve(strict=True)
    if not script.is_file() or script.suffix != ".py":
        raise ValueError("Snapshot provider must be an existing trusted Python file")
    root = workspace()
    result = run_program.run(
        [sys.executable, str(script)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=55,
        cwd=str(script.parent),
    )
    if result.returncode or len(result.stdout) > 12_000_000:
        raise ValueError("Snapshot provider failed or returned oversized output")
    status = None
    data = None
    for line in result.stdout.splitlines():
        if line.startswith("STATUS:"):
            status = json.loads(line[7:])
        elif line.startswith("JPEG_BASE64:"):
            data = base64.b64decode(line[12:], validate=True)
    if not isinstance(status, dict):
        raise ValueError("Snapshot provider did not report status")
    safe = {}
    for key in ("active", "state", "duration", "progress", "file_position", "file_size", "time"):
        value = status.get(key)
        if isinstance(value, (int, float, bool)) and math.isfinite(value):
            safe[key] = value
        elif key in {"state", "time"} and isinstance(value, str):
            safe[key] = value[:80]
    if not data:
        return {
            "status": safe,
            "frame_available": False,
            "message": "Provider returned status but no image",
            "printer_commands_sent": False,
        }
    image = _decode(data)
    _, metrics = _measure(image, box)
    name = "i7_snapshot_" + uuid4().hex + ".jpg"
    if not data.startswith(b"\xff\xd8"):
        raise ValueError("Expected JPEG capture")
    with os.fdopen(os.open(root / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
    return {
        "status": safe,
        "frame_available": True,
        "file": name,
        "metrics": metrics,
        "quality_flags": _quality(metrics),
        "printer_commands_sent": False,
        "note": "Image quality only; this is not a print safety or defect verdict.",
    }
