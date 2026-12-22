# Local SparkX i7 workflow (fork extension)

This fork adds five opt-in Kiln MCP tools for offline slicing and analysis with
the locally installed Creality Print application. It uses Kiln's existing
Creality CLI adapter and process runner rather than a second MCP server.

## Setup

Install Creality Print from its official source, and point Kiln at a dedicated
local directory containing the models/G-code you want to analyze. These are
operator-supplied environment settings, not MCP inputs:

    export KILN_I7_WORKSPACE="$HOME/print-workspace"
    export KILN_I7_SLICER_PATH="/Applications/Creality Print.app/Contents/MacOS/CrealityPrint"

Create the workspace directory if necessary. If the application is on another
volume, use its actual executable path instead. The plugin normally locates
the vendor presets at the application's Contents/Resources/profiles/Creality
directory. An operator may set KILN_I7_PROFILE_ROOT if installed elsewhere.
Never commit the local workspace, printer endpoints, user-specific configuration
or slicer output artifacts.

The installed vendor presets are resolved with their parent profiles in a new
per-slice output directory. The default selection is SparkX i7 0.4 mm nozzle,
0.20mm Standard, Generic PETG. Select nozzle, process and filament to match
the actual material and nozzle. The plugin checks the exact preset names,
compatibility, and output G-code metadata before reporting success.

## MCP tools

| Tool | Effect |
|---|---|
| i7_local_doctor | Check workspace, Creality executable and default vendor profiles |
| i7_slice_models | Slice 1-32 independent STLs, or one simple millimetre core 3MF; return G-code estimates and audit |
| i7_audit_gcode | Analyze an existing .gcode within the workspace, optionally comparing exclude-object definitions to expected objects |
| i7_create_plate | Generate a rectangular watertight STL, optionally with through holes |
| i7_arrange_stls | Pack independent watertight STLs into one basic core 3MF layout |

Example slice request:

    {"files":["part_a.stl","part_b.stl"],"nozzle":"0.4","process":"0.20mm Standard","filament":"Generic PETG"}

The plate tool uses trimesh for a box and Blender for through holes (optional;
set KILN_I7_BLENDER_PATH if the locally installed Blender executable is not
found). All dimensions and hole centers are in millimetres. The layout tool
uses conservative rectangular packing; it does not prove print clearance.

Use the existing Kiln tools for general CAD (compile_scad), model analysis
(analyze_printability), mesh repair, orientation and registered printer
status/camera. This plugin does not register, upload to, or control a printer.

## Geometry and estimates

Creality Print 7.3.3.6461 accepts multiple isolated STL files with --cli,
--need-gcode-file, --load-settings and --load-filaments. A basic core 3MF
may fail direct CLI parsing because it lacks a filament/nozzle mapping. The
extension converts independent core build items to individual binary STLs with
their mesh transforms, then slices them using the vendor presets. Creality
can auto-arrange objects; exact XY placement is not guaranteed. Review the
resulting layout. Projects carrying embedded slicer settings, colored faces,
component assemblies, alternate units or nonprintable items are deliberately
refused by the converter; use Kiln's native project workflow for those.

Estimates come from actual slicer metadata. The G-code audit examines early
bridge/overhang path lengths, first-layer raster regions, tagged brim/support
paths and EXCLUDE_OBJECT_DEFINE count. A region is not a physical object,
and cumulative bridge path length is not a bridge span. Arc paths may be
unmeasured, tags may be missing, and no audit guarantees successful printing
or independent cancellation/resume. An estimate is not measured print time.

The new tools are available in the standard/full/all MCP tiers.
Nothing here modifies machine settings, starts/resumes a print or sends commands
to a printer; use physical supervision and review the generated output.

## Tests

From the kiln package directory, run:

    python -m pytest tests/test_i7_local.py tests/test_plugin_loader.py tests/test_tool_tiers.py tests/test_slicer_creality.py -q

The tests use synthetic files and mocked subprocesses; actual Mac offline
regression was performed with the installed Creality Print 7.3.3.6461 engine
for a single STL, multiple STL files and a simple two-object core 3MF.
No private model or actual printer data is included.

## License

This extension remains part of the AGPL-3.0-or-later Kiln fork. Vendor profiles
are read from the user's installed application and are not redistributed here.
