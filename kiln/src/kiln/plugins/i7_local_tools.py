"""Opt-in SparkX i7 offline MCP plugin, discovered by Kiln's normal loader."""

from __future__ import annotations

from subprocess import TimeoutExpired
from typing import Any

from kiln import i7_local, i7_models
from kiln.tool_annotations import creates, read_only


class _I7LocalToolsPlugin:
    name = "i7_local_tools"
    description = "Verified local Creality Print profiles, slicing and G-code audits for SparkX i7"

    def register(self, mcp: Any) -> None:
        @mcp.tool(annotations=read_only("Check local i7 slicing setup"))
        def i7_local_doctor() -> dict:
            """Check the operator-configured local workspace, slicer and vendor profiles."""
            return i7_local.doctor()

        @mcp.tool(annotations=creates("Slice SparkX i7 models offline"))
        def i7_slice_models(
            files: list[str],
            nozzle: str = "0.4",
            process: str = "0.20mm Standard",
            filament: str = "Generic PETG",
        ) -> dict:
            """Slice up to 32 separate STL files or one simple core 3MF.

            Names are relative to the operator-configured KILN_I7_WORKSPACE.
            Select the actual installed nozzle, quality and filament profile.
            Reads only installed Creality official presets, verifies reported
            output settings and returns estimates plus path-risk reports.
            Core 3MF objects become independent STLs; Creality may rearrange
            them. Does not upload, start, resume or control a printer.
            """
            try:
                return {"success": True, **i7_local.slice_files(files, nozzle, process, filament)}
            except (ValueError, OSError, TimeoutExpired) as exc:
                return {"success": False, "message": str(exc), "printer_commands_sent": False}

        @mcp.tool(annotations=read_only("Audit local i7 G-code"))
        def i7_audit_gcode(file: str, expected_objects: int | None = None) -> dict:
            """Analyze existing workspace G-code without running it.

            Report estimates, early bridges, approximate first-layer regions,
            explicit support/brim paths, and exclude-object definitions. These
            are review signals, not a safety certificate or a recovery plan.
            """
            try:
                return {"success": True, **i7_local.audit_workspace_gcode(file, expected_objects)}
            except (ValueError, OSError) as exc:
                return {"success": False, "message": str(exc)}

        @mcp.tool(annotations=creates("Create a printable parameterized plate"))
        def i7_create_plate(
            output: str,
            x: float,
            y: float,
            z: float,
            hole_diameter: float = 4.0,
            holes: list[list[float]] | None = None,
        ) -> dict:
            """Make a rectangular STL with optional through holes in mm.

            Hole centers are measured from the lower left (0, 0).
            Uses trimesh or a fixed Blender script. Never overwrites a file.
            """
            try:
                return {"success": True, **i7_models.create_plate(output, x, y, z, hole_diameter, holes)}
            except (ValueError, OSError, TimeoutExpired) as exc:
                return {"success": False, "message": str(exc)}

        @mcp.tool(annotations=creates("Arrange independent STL parts"))
        def i7_arrange_stls(
            files: list[str],
            output: str,
            bed_x: float,
            bed_y: float,
            gap: float = 8.0,
        ) -> dict:
            """Arrange up to 32 watertight STLs on a rectangular bed, in mm.

            Outputs independent core 3MF items and placement bounds.
            Verify real bed clearance before use; slicing may rearrange items.
            """
            try:
                return {"success": True, **i7_models.arrange(files, output, bed_x, bed_y, gap)}
            except (ValueError, OSError, TimeoutExpired) as exc:
                return {"success": False, "message": str(exc)}


plugin = _I7LocalToolsPlugin()
