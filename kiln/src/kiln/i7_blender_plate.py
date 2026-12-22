"""Fixed Blender background script for bounded plate/through-hole dimensions."""

from __future__ import annotations

import json
import sys


def main() -> None:
    # Imported only inside Blender's Python interpreter.
    import bpy

    p = json.loads(sys.argv[sys.argv.index("--") + 1])
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.object.delete(use_global=False)
    x, y, z = p["x"], p["y"], p["z"]
    bpy.ops.mesh.primitive_cube_add(size=1, location=(x / 2, y / 2, z / 2))
    base = bpy.context.object
    base.dimensions = (x, y, z)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    for hx, hy in p["holes"]:
        bpy.ops.mesh.primitive_cylinder_add(
            vertices=64, radius=p["diameter"] / 2, depth=z + 2, location=(hx, hy, z / 2)
        )
        tool = bpy.context.object
        bpy.context.view_layer.objects.active = base
        modifier = base.modifiers.new(name="through_hole", type="BOOLEAN")
        modifier.operation = "DIFFERENCE"
        modifier.solver = "EXACT"
        modifier.object = tool
        bpy.ops.object.modifier_apply(modifier=modifier.name)
        bpy.data.objects.remove(tool, do_unlink=True)
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.wm.stl_export(filepath=p["output"], export_selected_objects=True)


if __name__ == "__main__":
    main()
