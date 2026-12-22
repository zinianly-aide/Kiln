"""Bounded local CAD helpers for the i7 workflow; no arbitrary scripts."""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from kiln import run_program
from kiln.i7_local import input_file, workspace

_NS = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"


def _output(name: str, extension: str) -> Path:
    root = workspace()
    if not name or Path(name).is_absolute():
        raise ValueError("Use a workspace-relative output name")
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != extension or not path.parent.is_dir():
        raise ValueError(f"Output must be an existing workspace directory and new {extension} filename")
    if path.exists():
        raise ValueError("Output already exists; choose another name")
    return path


def _mesh(path: Path):
    import trimesh

    mesh = trimesh.load_mesh(path, file_type="stl")
    if not isinstance(mesh, trimesh.Trimesh) or mesh.is_empty or len(mesh.faces) > 500_000:
        raise ValueError("Expected a nonempty STL of at most 500000 triangles")
    if not mesh.is_watertight:
        raise ValueError("STL is not watertight; repair it before layout")
    if not all(math.isfinite(float(v)) for v in mesh.bounds.flat):
        raise ValueError("Invalid STL coordinates")
    return mesh


def _summary(mesh) -> dict:
    return {
        "dimensions_mm": [round(float(v), 3) for v in mesh.extents],
        "triangles": len(mesh.faces),
        "watertight": bool(mesh.is_watertight),
        "volume_mm3": round(abs(float(mesh.volume)), 3),
    }


def _blender() -> Path:
    choices = (
        os.environ.get("KILN_I7_BLENDER_PATH"),
        shutil.which("blender"),
        "/Applications/Blender.app/Contents/MacOS/Blender",
    )
    for raw in choices:
        if raw:
            path = Path(raw).expanduser().resolve()
            if path.is_file() and os.access(path, os.X_OK) and path.name.lower() in ("blender", "blender.exe"):
                return path
    raise ValueError("Install Blender or set KILN_I7_BLENDER_PATH to its executable")


def create_plate(
    output: str,
    x: float,
    y: float,
    z: float,
    hole_diameter: float = 4.0,
    holes: list[list[float]] | None = None,
) -> dict:
    """A rectangular plate or block with optional cylindrical through holes."""
    path = _output(output, ".stl")
    holes = holes or []
    if not all(math.isfinite(v) and 0 < v <= 260 for v in (x, y, z, hole_diameter)):
        raise ValueError("Dimensions must be positive, finite and at most 260 mm")
    if len(holes) > 24:
        raise ValueError("At most 24 through holes")
    radius = hole_diameter / 2
    for index, h in enumerate(holes):
        if (
            len(h) != 2
            or not all(math.isfinite(v) for v in h)
            or not radius + 1 <= h[0] <= x - radius - 1
            or not radius + 1 <= h[1] <= y - radius - 1
            or any(math.dist(h, prior) < hole_diameter + 1 for prior in holes[:index])
        ):
            raise ValueError("Hole layout must retain at least 1 mm of edge/web material")
    import trimesh

    if not holes:
        mesh = trimesh.creation.box(extents=[x, y, z])
        mesh.apply_translation((x / 2, y / 2, z / 2))
        with path.open("xb") as stream:
            stream.write(mesh.export(file_type="stl"))
        return {"file": output, **_summary(mesh), "engine": "trimesh"}
    blender = _blender()
    with tempfile.TemporaryDirectory(prefix="i7_plate_", dir=workspace()) as directory:
        tmp = Path(directory) / "plate.stl"
        params = json.dumps(dict(x=x, y=y, z=z, diameter=hole_diameter, holes=holes, output=str(tmp)))
        script = Path(__file__).with_name("i7_blender_plate.py")
        result = run_program.run(
            [str(blender), "-b", "--factory-startup", "--python", str(script), "--", params],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=90,
        )
        if result.returncode or not tmp.is_file():
            raise ValueError("Blender did not generate the parameterized plate")
        mesh = _mesh(tmp)
        with path.open("xb") as stream, tmp.open("rb") as original:
            shutil.copyfileobj(original, stream)
    return {"file": output, **_summary(mesh), "engine": "Blender"}


def arrange(
    files: list[str],
    output: str,
    bed_x: float,
    bed_y: float,
    gap: float = 8.0,
) -> dict:
    """Conservative rectangular shelf packing into independent core 3MF items."""
    path = _output(output, ".3mf")
    if (
        not 1 <= len(files) <= 32
        or not all(math.isfinite(v) for v in (bed_x, bed_y, gap))
        or not 20 <= bed_x <= 400
        or not 20 <= bed_y <= 400
        or not 3 <= gap <= 30
    ):
        raise ValueError("Invalid bed/spacing or model count")
    parts = [(file, _mesh(input_file(file, {".stl"}))) for file in files]
    if sum(len(mesh.faces) for _, mesh in parts) > 500_000:
        raise ValueError("Layout exceeds 500000 triangles")
    parts.sort(key=lambda item: float(item[1].extents[1]), reverse=True)
    ET.register_namespace("", _NS)

    def tag(name: str) -> str:
        return "{" + _NS + "}" + name

    model = ET.Element(tag("model"), unit="millimeter")
    resources = ET.SubElement(model, tag("resources"))
    build = ET.SubElement(model, tag("build"))
    x = y = gap
    row = 0.0
    placements = []
    for index, (name, mesh) in enumerate(parts, 1):
        width, depth, height = map(float, mesh.extents)
        if min(width, depth, height) <= 0:
            raise ValueError("Degenerate STL dimensions")
        if x + width + gap > bed_x:
            x, y, row = gap, y + row + gap, 0.0
        if x + width + gap > bed_x or y + depth + gap > bed_y:
            raise ValueError("Parts do not fit; split into multiple plates")
        obj = ET.SubElement(resources, tag("object"), id=str(index), type="model", name=Path(name).stem)
        body = ET.SubElement(obj, tag("mesh"))
        vertices = ET.SubElement(body, tag("vertices"))
        triangles = ET.SubElement(body, tag("triangles"))
        for a, b, c in mesh.vertices:
            ET.SubElement(vertices, tag("vertex"), x=str(float(a)), y=str(float(b)), z=str(float(c)))
        for a, b, c in mesh.faces:
            ET.SubElement(triangles, tag("triangle"), v1=str(int(a)), v2=str(int(b)), v3=str(int(c)))
        low = mesh.bounds[0]
        t = f"1 0 0 0 1 0 0 0 1 {x - float(low[0])} {y - float(low[1])} {-float(low[2])}"
        ET.SubElement(build, tag("item"), objectid=str(index), transform=t)
        placements.append(
            dict(
                file=Path(name).name,
                object_id=index,
                x_mm=round(x, 3),
                y_mm=round(y, 3),
                width_mm=round(width, 3),
                depth_mm=round(depth, 3),
            )
        )
        row = max(row, depth)
        x += width + gap
    types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>'
    )
    rels = (
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
        "</Relationships>"
    )
    with path.open("xb") as stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", types)
        archive.writestr("_rels/.rels", rels)
        archive.writestr("3D/3dmodel.model", ET.tostring(model, encoding="utf-8", xml_declaration=True))
    return {
        "file": output,
        "independent_objects": len(placements),
        "placements": placements,
        "note": "Conservative 2D packing, not clearance/orientation verification. Creality may rearrange at slice time.",
    }
