"""Convert simple, single-material core 3MF build items to distinct STLs.

Creality Print 7.3 can reject ordinary core 3MF with an incomplete nozzle
mapping. The native multi-STL path avoids using an implicit project profile.
No attempt is made to translate paint, supports, slicer projects or components.
"""

from __future__ import annotations

import math
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

_NS = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
_MODEL = "3D/3dmodel.model"
_LIMIT = 64 * 1024 * 1024
_MAX_TRIANGLES = 500_000
_IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)


def _xyz(vertex: ET.Element, matrix: tuple[float, ...]) -> tuple[float, float, float]:
    xyz = tuple(float(vertex.attrib[k]) for k in ("x", "y", "z"))
    result = tuple(sum(xyz[i] * matrix[3 * i + j] for i in range(3)) + matrix[9 + j] for j in range(3))
    if not all(math.isfinite(v) and abs(v) < 10000 for v in result):
        raise ValueError("3MF has invalid coordinates")
    return result  # type: ignore[return-value]


def _transform(item: ET.Element) -> tuple[float, ...]:
    text = item.get("transform")
    matrix = tuple(float(v) for v in text.split()) if text else _IDENTITY
    if len(matrix) != 12 or not all(math.isfinite(v) for v in matrix):
        raise ValueError("Invalid 3MF transform")
    a, b, c, d, e, f, g, h, i = matrix[:9]
    det = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    if det <= 1e-10:
        raise ValueError("Reflected or singular 3MF transforms are not supported")
    return matrix


def extract_core_stls(source: Path, destination: Path) -> list[Path]:
    """Read one bounded, uncolored core model; emit each build item separately.

    Uses the source affine transforms, but Creality's subsequent automatic
    packing can move/rotate the objects; the exact plate layout is not promised.
    """
    if not source.is_file() or source.stat().st_size > _LIMIT:
        raise ValueError("Core 3MF must be a file no larger than 64 MB")
    if not zipfile.is_zipfile(source):
        raise ValueError("Not a valid 3MF archive")
    with zipfile.ZipFile(source) as archive:
        names = archive.namelist()
        if len(names) > 256 or any(name.lower().startswith("metadata/") for name in names):
            raise ValueError("Slicer projects/metadata need the native Kiln project workflow")
        if names.count(_MODEL) != 1:
            raise ValueError("Only a single standard core 3MF model is supported")
        info = archive.getinfo(_MODEL)
        if info.file_size > _LIMIT:
            raise ValueError("3MF model exceeds 64 MB uncompressed")
        with archive.open(info) as stream:
            raw = stream.read(_LIMIT + 1)
    if len(raw) > _LIMIT or b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise ValueError("Unsafe or oversized model XML")
    root = ET.fromstring(raw)
    if root.tag != _NS + "model" or root.get("unit", "millimeter") != "millimeter":
        raise ValueError("Only millimetre core 3MF is supported")
    resources = root.find(_NS + "resources")
    build = root.find(_NS + "build")
    if resources is None or build is None:
        raise ValueError("3MF resources/build missing")
    if any(x.tag != _NS + "object" for x in resources):
        raise ValueError("Material or extension resources are not supported")
    objects: dict[str, ET.Element] = {}
    for obj in resources:
        ident = obj.get("id", "")
        if not ident or ident in objects or obj.get("type", "model") != "model" or obj.get("pid") is not None:
            raise ValueError("Unsupported or invalid 3MF object")
        mesh = obj.find(_NS + "mesh")
        if mesh is None or obj.find(_NS + "components") is not None:
            raise ValueError("Component assemblies need the native Kiln project workflow")
        objects[ident] = mesh
    if any(item.tag != _NS + "item" for item in build) or not 1 <= len(build) <= 32:
        raise ValueError("Provide 1-32 independent core 3MF build items")
    if any(item.get("printable", "true") != "true" for item in build):
        raise ValueError("Non-printable build items are not supported")

    destination.mkdir(parents=True, exist_ok=False)
    paths = []
    total = 0
    for index, item in enumerate(build, 1):
        mesh = objects.get(item.get("objectid", ""))
        if mesh is None:
            raise ValueError("3MF build object not found")
        vertices = mesh.find(_NS + "vertices")
        triangles = mesh.find(_NS + "triangles")
        if vertices is None or triangles is None or len(vertices) > _MAX_TRIANGLES * 3:
            raise ValueError("Invalid core mesh")
        if not 1 <= len(triangles) <= _MAX_TRIANGLES - total:
            raise ValueError("3MF exceeds triangle budget")
        total += len(triangles)
        matrix = _transform(item)
        points = [_xyz(v, matrix) for v in vertices]
        path = destination / f"object_{index:02d}.stl"
        with path.open("xb") as stream:
            stream.write(b"Kiln i7 independent core 3MF object".ljust(80, b"\0"))
            stream.write(struct.pack("<I", len(triangles)))
            for triangle in triangles:
                if triangle.tag != _NS + "triangle" or set(triangle.attrib) - {"v1", "v2", "v3"}:
                    raise ValueError("Colored or extended triangles are not supported")
                indices = [int(triangle.attrib[key]) for key in ("v1", "v2", "v3")]
                if any(i < 0 or i >= len(points) for i in indices):
                    raise ValueError("Invalid 3MF triangle indices")
                a, b, c = (points[i] for i in indices)
                u = tuple(b[i] - a[i] for i in range(3))
                v = tuple(c[i] - a[i] for i in range(3))
                cross = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
                length = math.hypot(*cross)
                if length <= 1e-12:
                    raise ValueError("Degenerate core 3MF triangle")
                normal = tuple(n / length for n in cross)
                stream.write(struct.pack("<12fH", *normal, *a, *b, *c, 0))
        paths.append(path)
    return paths
