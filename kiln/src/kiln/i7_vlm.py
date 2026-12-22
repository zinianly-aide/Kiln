"""Local-only bounded visual print review using a trusted llama.cpp MTMD CLI."""

from __future__ import annotations

import io
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from kiln import run_program
from kiln.i7_local import input_file, workspace
from kiln.i7_vision import _DEFAULT_ROI, _decode, _measure, _quality, _roi_bounds, _time_candidate, timeline

_VISIBILITY = ("usable", "unclear")
_OBSERVATIONS = ("no_obvious_issue", "loose_filament", "lifted_edge", "displaced_part", "uncertain")
_SCHEMA = {
    "type": "object",
    "properties": {
        "visibility": {"type": "string", "enum": list(_VISIBILITY)},
        "observation": {"type": "string", "enum": list(_OBSERVATIONS)},
    },
    "required": ["visibility", "observation"],
    "additionalProperties": False,
}
_PROMPT = (
    "Inspect only this photo of a 3D printer build area. Classify visible evidence, not safety. "
    "Choose loose_filament only for visible tangled or loose extruded material, lifted_edge only "
    "for a visible raised part edge, displaced_part only for a visibly detached or displaced part. "
    "Do not infer a shift from expected geometry you cannot see. "
    "If the bed or part is obscured, low resolution, blurred, or you are unsure, "
    "choose visibility unclear and observation uncertain. "
    "If clear, no_obvious_issue means only no obvious visible issue in this frame; "
    "never implies a safe or successful print. Return JSON only."
)


def _engine() -> tuple[Path, Path, Path]:
    """Only operator-configured existing local files; no remote models or request-supplied URLs."""
    raw = os.environ.get("KILN_I7_VLM_CLI") or shutil.which("llama-mtmd-cli")
    if not raw:
        raise ValueError("Configure KILN_I7_VLM_CLI to a trusted installed llama-mtmd-cli")
    cli = Path(raw).expanduser().resolve(strict=True)
    if (
        cli.name.lower() not in {"llama-mtmd-cli", "llama-mtmd-cli.exe"}
        or not cli.is_file()
        or not os.access(cli, os.X_OK)
    ):
        raise ValueError("Expected a trusted executable llama-mtmd-cli")
    models = []
    for key in ("KILN_I7_VLM_MODEL", "KILN_I7_VLM_MMPROJ"):
        v = os.environ.get(key)
        if not v:
            raise ValueError("Configure local GGUF model and projector with KILN_I7_VLM_MODEL and KILN_I7_VLM_MMPROJ")
        p = Path(v).expanduser().resolve(strict=True)
        if not p.is_file() or p.suffix.lower() != ".gguf":
            raise ValueError("Model and projector must be existing local GGUF files")
        with p.open("rb") as f:
            if f.read(4) != b"GGUF":
                raise ValueError("Invalid GGUF header")
        models.append(p)
    if models[0] == models[1]:
        raise ValueError("Model and vision projector must be distinct files")
    return cli, models[0], models[1]


def doctor() -> dict:
    """Check configuration only; does not load model or claim compatibility."""
    try:
        _, model, projector = _engine()
        workspace()
    except (OSError, ValueError):
        return {"configured": False, "message": "Check the local workspace, CLI and two GGUF file settings."}
    return {
        "configured": True,
        "backend": "llama.cpp mtmd local CLI",
        "model": model.name,
        "model_bytes": model.stat().st_size,
        "projector_bytes": projector.stat().st_size,
        "note": "Configuration check only. Run a review to verify inference.",
    }


def _parse(stdout: str) -> dict:
    if len(stdout) > 10000:
        raise ValueError("Oversized model result")
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ValueError("The local VLM did not return valid JSON") from exc
    if (
        not isinstance(data, dict)
        or set(data) != {"visibility", "observation"}
        or data["visibility"] not in _VISIBILITY
        or data["observation"] not in _OBSERVATIONS
    ):
        raise ValueError("The local VLM returned invalid observation fields")
    # Never expose a negative result for an unclear image.
    if data["visibility"] != "usable":
        data["observation"] = "uncertain"
    return data


def _crop(name: str, roi: list[float] | None, output: Path) -> tuple[dict, list[str]]:
    path = input_file(name, {".jpg", ".jpeg", ".png"})
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("Image exceeds 8 MB")
    data = path.read_bytes()
    box = _roi_bounds(roi)
    _, metrics = _measure(_decode(data), box)
    flags = _quality(metrics)
    rect = _DEFAULT_ROI if roi is None else roi
    try:
        with Image.open(io.BytesIO(data)) as image:
            w, h = image.size
            crop = image.crop((int(rect[0] * w), int(rect[1] * h), int(rect[2] * w), int(rect[3] * h))).convert("RGB")
            if min(crop.size) < 48:
                flags.append("crop_too_small")
            crop.thumbnail((768, 768), Image.Resampling.LANCZOS)
            crop.save(output, format="JPEG", quality=92)
    except (OSError, UnidentifiedImageError) as exc:
        raise ValueError("Image could not be cropped") from exc
    return metrics, flags


def review(
    files: list[str],
    roi: list[float] | None = None,
    gpu_layers: int = 99,
    capture_elapsed_seconds: list[float] | None = None,
    gcode: str | None = None,
    same_gcode_confirmed: bool = False,
) -> dict:
    """One to three selected local bed frames, with an optional recorded elapsed time per frame."""
    if not 1 <= len(files) <= 3 or not 0 <= gpu_layers <= 99:
        raise ValueError("Review 1-3 images; GPU layers must be 0-99")
    _roi_bounds(roi)
    if capture_elapsed_seconds is not None and (
        len(files) != len(capture_elapsed_seconds)
        or not all(math.isfinite(v) and 0 <= v <= 31 * 86400 for v in capture_elapsed_seconds)
    ):
        raise ValueError("Provide one valid job elapsed time for each frame")
    if gcode is not None and (not same_gcode_confirmed or capture_elapsed_seconds is None):
        raise ValueError("Layer mapping needs recorded elapsed times and independently confirmed matching G-code")
    index = timeline(input_file(gcode, {".gcode"})) if gcode else None
    cli, model, projector = _engine()
    rows = []
    # All temporary cropped images stay local; no HTTP, no camera activation or action.
    with tempfile.TemporaryDirectory(prefix="i7_vlm_", dir=workspace()) as d:
        root = Path(d)
        schema = root / "schema.json"
        schema.write_text(json.dumps(_SCHEMA))
        for i, name in enumerate(files):
            crop = root / "bed.jpg"
            metrics, flags = _crop(name, roi, crop)
            row = {"file": name, "quality_flags": flags, "image_metrics": metrics}
            if capture_elapsed_seconds is not None:
                row["elapsed_seconds"] = capture_elapsed_seconds[i]
                if index:
                    row["layer_mapping"] = _time_candidate(index, capture_elapsed_seconds[i])
            if flags:
                row.update(visibility="unclear", observation="uncertain", status="quality_rejected")
                rows.append(row)
                continue
            start = time.monotonic()
            command = [
                str(cli),
                "-m",
                str(model),
                "-mm",
                str(projector),
                "--image",
                str(crop),
                "-p",
                _PROMPT,
                "-ngl",
                str(gpu_layers),
                "-c",
                "4096",
                "-n",
                "96",
                "--temp",
                "0",
                "-s",
                "42",
                "--no-warmup",
                "-jf",
                str(schema),
            ]
            try:
                result = run_program.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
                if result.returncode:
                    raise ValueError("Local VLM process exited unsuccessfully")
                row.update(_parse(result.stdout), status="inferred")
            except (OSError, ValueError, subprocess.TimeoutExpired):
                row.update(visibility="unclear", observation="uncertain", status="inference_unavailable")
            row["inference_seconds"] = round(time.monotonic() - start, 3)
            rows.append(row)
    return {
        "backend": "llama.cpp mtmd local CLI",
        "model": model.name,
        "frames": rows,
        "frames_reviewed": len(rows),
        "model_inferences": sum(r["status"] == "inferred" for r in rows),
        "candidate_count": sum(r["observation"] not in {"uncertain", "no_obvious_issue"} for r in rows),
        "uncertain_count": sum(r["observation"] == "uncertain" for r in rows),
        "printer_commands_sent": False,
        "limitations": [
            "Uncalibrated VLM observations; may miss or hallucinate defects. No safety or completion verdict.",
            "Review candidate and unclear frames manually; no motion, restart or other printer actions.",
            "Only the designated bed crop is supplied to the local CLI.",
        ],
    }


def main() -> None:
    """Standalone local CLI for Mac and compatible Android/Termux runtimes."""
    import argparse

    parser = argparse.ArgumentParser(description="Offline i7 visual evidence review")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("doctor", help="Check local configuration without loading the model")
    inspect = sub.add_parser("review", help="Review one to three workspace still images")
    inspect.add_argument("files", nargs="+")
    inspect.add_argument("--roi", nargs=4, type=float)
    inspect.add_argument("--gpu-layers", type=int, default=99)
    inspect.add_argument("--elapsed", nargs="+", type=float)
    inspect.add_argument("--gcode")
    inspect.add_argument("--same-gcode-confirmed", action="store_true")
    args = parser.parse_args()
    try:
        result = (
            doctor()
            if args.command == "doctor"
            else review(args.files, args.roi, args.gpu_layers, args.elapsed, args.gcode, args.same_gcode_confirmed)
        )
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
