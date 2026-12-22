# Local SparkX i7 workflow (fork extension)

This fork adds opt-in Kiln MCP tools for offline slicing, visual evidence review and analysis with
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

The five original tools are available in standard/full/all; the five visual evidence and VLM tools are in full/all.
Nothing here modifies machine settings, starts/resumes a print or sends commands
to a printer; use physical supervision and review the generated output.

## Visual evidence and estimated layer timeline (full/all tiers)

The visual extension is local and opt-in. It does not start a print, change
machine state, upload camera media, install a service, or promise safe
unattended printing. Configure an operator-owned camera aimed only at the
printer bed. The default normalized ROI is [0.05, 0.04, 0.95, 0.47]; adjust
it to the actual camera viewpoint.

| Tool | Effect |
|---|---|
| i7_capture_snapshot | Read existing trusted capture provider once and save a private JPEG in the workspace if available |
| i7_review_timelapse | Review up to 120 chronological stills or sampled local video frames for image quality and persistent changes |
| i7_gcode_position | Map elapsed time to an estimated M73 layer bracket, or a confirmed matching G-code byte position to a candidate layer |

For snapshot capture, an operator can provide a **previously reviewed
read-only** Python script via KILN_I7_SNAPSHOT_SCRIPT. No MCP input can select
the script, its arguments, arbitrary URLs or endpoints. The script is
trusted local code, invoked without arguments, and uses this stdout contract:

    STATUS:{"active":true,"state":"printing","duration":120,"file_position":12345,"file_size":123456}
    JPEG_BASE64:<base64 JPEG bytes if available>

If the provider returns status only (e.g. inactive/paused), Kiln explicitly
reports that no frame was captured. Only selected status fields are
returned. Images are stored in the local workspace with private file
permissions; review that workspace's permissions and retention policy.
Never commit camera settings, photos or print-job data.

For chronological stills with irregular timestamps, supply
capture_elapsed_seconds (one monotonic job-elapsed value per image). For a
video (MP4/MOV/MKV), install FFmpeg locally and supply the actual acquisition
interval between original frames, **not** playback frame duration. An
optional stride samples every Nth source frame. Bounded processing stops
after 120 sampled frames and reports truncation. For example:

    {"files":["capture.mp4"],"capture_interval_seconds":15,"video_stride":4,"gcode":"job.gcode"}

If a timelapse was captured once per layer, intervals are usually not
constant; use actual recorded per-frame elapsed times as ordered stills.
Do not use an unrelated G-code file for layer mapping. Estimated time is
mapped against M73 percent markers with a surrounding layer range; warm-up,
pauses and speed adjustments may shift the actual layer. A byte position
requires independent confirmation that the file is identical plus exact
reported file size. It indicates parser location, not completion of
extrusion.

The image heuristic flags extreme darkness, exposure, low contrast and a
persistent scene change above a 15% changed-pixel threshold (after
subtracting uniform brightness changes). It does NOT classify spaghetti,
adhesion, warping or completed parts. Normal bed/toolhead movement,
different lighting and viewpoint changes can produce false positives;
fine or gradual defects can produce false negatives. A missing signal is
not a safety result. Manually review candidate frames; do not automate
resumption or other machine commands.

## On-device multimodal review (full/all tiers)

The local visual model is optional. Use a trusted llama.cpp build with
llama-mtmd-cli, a compatible quantized GGUF model and vision projector.
The tested Mac configuration used MiniCPM-V 4.7 1B Q4_K_M and its matching
F16 4x projector (approximately 1.5 GiB together), llama.cpp build 11551,
Apple Silicon Metal and the installed Kiln Python environment. No model
weights or private configurations are distributed by this fork.

    export KILN_I7_VLM_CLI=/path/to/llama-mtmd-cli
    export KILN_I7_VLM_MODEL=/path/to/model.gguf
    export KILN_I7_VLM_MMPROJ=/path/to/mmproj.gguf
    python -m kiln.i7_vlm doctor
    python -m kiln.i7_vlm review capture.jpg

Use a local workspace-relative JPEG or PNG. Set a normalized ROI that only
contains the printer bed; the cropped image and temporary schema stay in a
private temporary directory inside the workspace. The model sees no
original un-cropped frame. CPU execution can be selected with
--gpu-layers 0 if your installed runtime supports the model. The standalone
CLI does not initialize the printer-control service.

| Tool | Effect |
|---|---|
| i7_vlm_doctor | Check local configuration without loading the model |
| i7_vlm_review | Analyze one to three selected bed images using the local, schema-constrained VLM |

For timelapses, first call i7_review_timelapse. Candidate events now include
before_frame_index, first_changed_frame_index and persistence_frame_index,
which let you select a few original frames for VLM review instead of
running inference over every frame. For frame time-to-layer association
provide recorded capture_elapsed_seconds, gcode and same_gcode_confirmed
only when the exact job G-code has been independently verified.
The model reports visible candidate loose filament, raised edges,
displaced parts, no obvious visible issue, or uncertainty. It cannot
determine success, completion or safe resumption. Unclear input, rejected
quality, malformed JSON, timeout or failed inference all produce uncertainty;
the system must not interpret uncertainty as normal. Mac verification on
three low-resolution real historical print images produced three uncertain
results within about 5.6 seconds total. This measures runtime/contract
behavior, not detection accuracy. Better lighting/framing and a human-
labelled test set are required to quantify false positives and negatives.

The CLI contract uses local filesystem paths and has no server dependency.
Android/Termux portability still requires a compatible ARM64 llama.cpp
multimodal executable, local compatible GGUFs and Python dependencies.
Android acceleration and throughput have NOT been validated on a phone.

## Tests

From the kiln package directory, run:

    python -m pytest tests/test_i7_vlm.py tests/test_i7_vision.py tests/test_i7_local.py tests/test_plugin_loader.py tests/test_tool_tiers.py tests/test_slicer_creality.py -q

The tests use synthetic files and mocked subprocesses; actual Mac offline
regression was performed with the installed Creality Print 7.3.3.6461 engine
for a single STL, multiple STL files and a simple two-object core 3MF.
No private model or actual printer data is included.

## License

This extension remains part of the AGPL-3.0-or-later Kiln fork. Vendor profiles
are read from the user's installed application and are not redistributed here.
