"""Opt-in, local SparkX i7 slicing using installed Creality Print presets.

The operator controls all paths through environment variables; tools accept
workspace-relative model/G-code names only. This module never opens a
printer connection, uploads files, starts prints or changes machine settings.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

from kiln import run_program
from kiln.i7_core_3mf import extract_core_stls
from kiln.i7_gcode_audit import audit_gcode
from kiln.slicer_creality import command_for, named_creality_print

_MAX_INPUT_BYTES = 200 * 1024 * 1024
_NOZZLES = {"0.2", "0.4", "0.6", "0.8"}


def workspace() -> Path:
    raw = os.environ.get("KILN_I7_WORKSPACE")
    if not raw:
        raise ValueError("Set KILN_I7_WORKSPACE to an existing local model directory first")
    root = Path(raw).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("KILN_I7_WORKSPACE must be an existing directory")
    return root


def input_file(name: str, extensions: set[str]) -> Path:
    root = workspace()
    if not name or Path(name).is_absolute():
        raise ValueError("Use a workspace-relative filename")
    path = (root / name).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file() or path.suffix.lower() not in extensions:
        raise ValueError("Input must be a file of the requested type within the workspace")
    if path.stat().st_size > _MAX_INPUT_BYTES:
        raise ValueError("Input exceeds 200 MB")
    return path


def executable() -> Path:
    configured = os.environ.get("KILN_I7_SLICER_PATH") or os.environ.get("KILN_SLICER_PATH")
    candidates = [
        configured,
        shutil.which("CrealityPrint"),
        shutil.which("crealityprint"),
        "/Applications/Creality Print.app/Contents/MacOS/CrealityPrint",
        str(Path.home() / "Applications/Creality Print.app/Contents/MacOS/CrealityPrint"),
    ]
    for raw in candidates:
        if raw:
            path = Path(raw).expanduser().resolve()
            if path.is_file() and os.access(path, os.X_OK) and named_creality_print(str(path)):
                return path
    raise ValueError("Set KILN_I7_SLICER_PATH to the installed CrealityPrint executable")


def profile_root(exe: Path) -> Path:
    configured = os.environ.get("KILN_I7_PROFILE_ROOT")
    root = (
        Path(configured).expanduser() if configured else exe.parent.parent / "Resources/profiles/Creality"
    ).resolve()
    if not all((root / kind).is_dir() for kind in ("machine", "process", "filament")):
        raise ValueError("Set KILN_I7_PROFILE_ROOT to Creality Print's installed profiles/Creality directory")
    return root


def _preset(folder: Path, name: str, chain: tuple[str, ...] = ()) -> dict:
    """Resolve vendor preset inheritance without accepting paths/foreign files."""
    if not name or Path(name).name != name or name in (".", "..") or name in chain or len(chain) > 16:
        raise ValueError("Invalid profile name or inheritance chain")
    path = folder / (name + ".json")
    if not path.resolve().is_relative_to(folder.resolve()) or not path.is_file():
        raise ValueError(f"Installed vendor preset not found: {name}")
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Vendor preset exceeds 2 MB")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Vendor preset must be a JSON object")
    parent = data.get("inherits")
    if parent:
        if not isinstance(parent, str):
            raise ValueError("Invalid profile inheritance")
        data = {**_preset(folder, parent, (*chain, name)), **data}
    data.pop("inherits", None)
    return data


def _first(value: Any) -> str:
    return str(value[0] if isinstance(value, list) and value else value or "")


def _numeric_equal(left: Any, right: Any) -> bool:
    try:
        return math.isclose(float(_first(left)), float(_first(right)), abs_tol=1e-6)
    except (ValueError, TypeError):
        return False


def resolve_profiles(
    profiles: Path,
    nozzle: str = "0.4",
    process: str = "0.20mm Standard",
    filament: str = "Generic PETG",
) -> tuple[dict, dict, dict]:
    if nozzle not in _NOZZLES:
        raise ValueError("Nozzle must be 0.2, 0.4, 0.6 or 0.8")
    model = f"SPARKX i7 {nozzle} nozzle"
    machine = _preset(profiles / "machine", model)
    quality = _preset(profiles / "process", f"{process} @{model}")
    material = _preset(profiles / "filament", f"{filament} @{model}")
    if machine.get("name") != model or machine.get("printer_model") != "SPARKX i7":
        raise ValueError("Machine profile must be the exact installed SparkX i7 preset")
    if not _numeric_equal(machine.get("nozzle_diameter"), nozzle):
        raise ValueError("Installed machine preset nozzle does not match request")
    if quality.get("name") != f"{process} @{model}" or material.get("name") != f"{filament} @{model}":
        raise ValueError("Resolved process/filament does not match the selected name")
    for spec in (quality, material):
        if model not in spec.get("compatible_printers", []):
            raise ValueError("Selected preset does not declare compatibility with this i7 nozzle")
    if not _first(material.get("filament_type")) or not _first(quality.get("layer_height")):
        raise ValueError("Incomplete installed profiles")
    return machine, quality, material


def doctor() -> dict:
    result = {
        "workspace_ready": False,
        "slicer_ready": False,
        "default_profiles_ready": False,
        "printer_write_tools": False,
        "issues": [],
    }
    try:
        result["workspace_ready"] = bool(workspace())
    except (OSError, ValueError) as exc:
        result["issues"].append(str(exc))
    try:
        exe = executable()
        result["slicer_ready"] = True
        root = profile_root(exe)
        resolve_profiles(root)
        result["default_profiles_ready"] = True
    except (OSError, ValueError) as exc:
        result["issues"].append(str(exc))
    return result


def _verify_output(report: dict, machine: dict, process: dict, filament: dict) -> None:
    settings = report["settings"]
    estimates = report["estimates"]
    expected = {
        "printer_model": machine.get("printer_model"),
        "printer_settings_id": machine.get("name"),
        "print_settings_id": process.get("name"),
        "filament_settings_id": filament.get("name"),
        "filament_type": _first(filament.get("filament_type")),
    }
    for field, value in expected.items():
        if not value or settings.get(field, "").strip('"') != value:
            raise ValueError(f"G-code did not verify the selected {field}; output must not be used")
    for field, setting in (
        ("nozzle_diameter", machine.get("nozzle_diameter")),
        ("layer_height", process.get("layer_height")),
    ):
        if not _numeric_equal(settings.get(field), setting):
            raise ValueError(f"G-code did not verify selected {field}; output must not be used")
    if not estimates.get("time_seconds") or not estimates.get("material_g") or not report["observed_layer_markers"]:
        raise ValueError("G-code missing slice estimates or layer markers; output must not be used")


def slice_files(
    files: list[str],
    nozzle: str = "0.4",
    process: str = "0.20mm Standard",
    filament: str = "Generic PETG",
) -> dict:
    """Slice independent STLs or one simple core 3MF with exact vendor presets."""
    if not 1 <= len(files) <= 32:
        raise ValueError("Select 1-32 separate STL files or one core 3MF")
    inputs = [input_file(name, {".stl", ".3mf"}) for name in files]
    core_3mf = any(p.suffix.lower() == ".3mf" for p in inputs)
    if core_3mf and len(inputs) != 1:
        raise ValueError("Pass a single core 3MF or a list of STLs, not mixed files")
    exe = executable()
    machine, quality, material = resolve_profiles(profile_root(exe), nozzle, process, filament)
    root = workspace()
    out = root / ("i7_slice_" + uuid.uuid4().hex)
    out.mkdir(mode=0o700)
    if core_3mf:
        inputs = extract_core_stls(inputs[0], out / "extracted_stls")
    presets = []
    for label, data in (("machine", machine), ("process", quality), ("filament", material)):
        path = out / (label + ".json")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        presets.append(path)
    cmd = command_for(
        [
            str(exe),
            "--slice",
            "0",
            "--outputdir",
            str(out),
            "--load-settings",
            f"{presets[0]};{presets[1]}",
            "--load-filaments",
            str(presets[2]),
            *[str(path) for path in inputs],
        ]
    )
    with (out / "slicer.log").open("w", encoding="utf-8") as log:
        result = run_program.run(
            cmd, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, timeout=300, cwd=str(out)
        )
    paths = sorted(out.glob("plate_*.gcode"))
    if result.returncode or not paths:
        raise ValueError(f"Creality CLI slicing failed; inspect {out.name}/slicer.log")
    reports = []
    for path in paths:
        if path.is_symlink():
            raise ValueError("Unexpected symlink in slicer result")
        report = audit_gcode(path, expected_objects=len(inputs) if len(paths) == 1 else None)
        _verify_output(report, machine, quality, material)
        reports.append(report)
    return {
        "directory": out.name,
        "source_object_count": len(inputs),
        "reports": reports,
        "converted_core_3mf": core_3mf,
        "printer_commands_sent": False,
        "note": "Offline slice only; Creality may auto-arrange the parts. Review plate position, object IDs and audit before printing. No physical print was started.",
    }


def audit_workspace_gcode(file: str, expected_objects: int | None = None) -> dict:
    return audit_gcode(input_file(file, {".gcode"}), expected_objects)
