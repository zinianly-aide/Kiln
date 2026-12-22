"""Synthetic visual evidence and timeline tests. No printer or camera required."""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess

import numpy as np
import pytest
from PIL import Image

from kiln import i7_vision


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv("KILN_I7_WORKSPACE", str(tmp_path))
    return tmp_path


@pytest.fixture
def gc(work):
    path = work / "job.gcode"
    path.write_bytes(
        b"; estimated printing time (normal mode) = 10m\nM73 P0 R10\n;LAYER_CHANGE\nM73 P10 R9\n;LAYER_CHANGE\nM73 P20 R8\n;LAYER_CHANGE\nM73 P30 R7\n;LAYER_CHANGE\nM73 P100 R0\n"
    )
    return path


def _frames(work):
    a = np.tile(np.linspace(45, 190, 160, dtype=np.uint8), (90, 1))
    b = a.copy()
    b[10:50, 20:90] = 240
    for i, img in enumerate([a, a, b, b]):
        Image.fromarray(img).save(work / f"frame{i}.png")
    return [f"frame{i}.png" for i in range(4)]


def test_timeline(gc):
    report = i7_vision.lookup(gc.name, 120)
    assert report["estimated_seconds"] == 600 and report["approx_slicer_percent"] == 20
    assert report["candidate_layer_range"][0] <= 2 <= report["candidate_layer_range"][1]
    data = gc.read_bytes()
    with pytest.raises(ValueError, match="confirmation"):
        i7_vision.lookup(gc.name, file_position=data.index(b"M73 P20"), reported_file_size=len(data))
    report = i7_vision.lookup(
        gc.name, file_position=data.index(b"M73 P20"), reported_file_size=len(data), same_gcode_confirmed=True
    )
    assert report["candidate_layer"] == 2
    assert i7_vision.lookup(gc.name, 800)["mapping"] == "unavailable"


def test_change_and_interval(work, gc):
    result = i7_vision.review(_frames(work), 60, 60, roi=[0, 0, 1, 1], gcode=gc.name)
    assert result["frames_reviewed"] == 4
    events = result["candidate_events"]
    assert len(events) == 1
    assert events[0]["first_observed_interval_seconds"] == [120, 180]
    assert events[0]["candidate_gcode_start"]["mapping"] == "estimated_m73_percent"
    assert result["verdict"] == "review"


def test_uniform_light_is_not_scene_change(work):
    a = np.tile(np.linspace(45, 170, 160, dtype=np.uint8), (90, 1))
    files = []
    for i, im in enumerate([a, a + 20, a + 20]):
        name = f"lamp{i}.png"
        Image.fromarray(im).save(work / name)
        files.append(name)
    assert not i7_vision.review(files, 10, roi=[0, 0, 1, 1])["candidate_events"]


def test_dark_and_invalid(work):
    Image.new("L", (160, 90)).save(work / "dark.png")
    assert i7_vision.review(["dark.png"], 10)["quality_flag_count"] == 1
    with pytest.raises(ValueError, match="ROI"):
        i7_vision.review(["dark.png"], 10, roi=[0, 0, 0.01, 0.01])
    with pytest.raises(ValueError, match="interval"):
        i7_vision.review(["dark.png"], 0)
    with pytest.raises((ValueError, OSError)):
        i7_vision.review(["../private.jpg"], 10)


def test_snapshot_provider(work, monkeypatch):
    script = work / "provider.py"
    buf = io.BytesIO()
    Image.new("RGB", (160, 90), (100, 120, 140)).save(buf, format="JPEG")
    payload = base64.b64encode(buf.getvalue()).decode()
    status = {
        "active": True,
        "state": "printing",
        "file_position": 30,
        "file_size": 50,
        "filename": "private.gcode",
        "message": "private",
    }
    script.write_text(
        "print(" + repr("STATUS:" + json.dumps(status)) + ")\nprint(" + repr("JPEG_BASE64:" + payload) + ")"
    )
    monkeypatch.setenv("KILN_I7_SNAPSHOT_SCRIPT", str(script))
    result = i7_vision.snapshot()
    assert result["frame_available"] and (work / result["file"]).exists()
    assert "filename" not in result["status"] and "message" not in result["status"]
    script.write_text("print(" + repr('STATUS:{"active":false,"state":"idle"}') + ")")
    assert not i7_vision.snapshot()["frame_available"]
    monkeypatch.delenv("KILN_I7_SNAPSHOT_SCRIPT")
    with pytest.raises(ValueError, match="Configure"):
        i7_vision.snapshot()


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="FFmpeg not installed")
def test_video_decode(work):
    _frames(work)
    dest = work / "clip.mp4"
    subprocess.run(
        [
            shutil.which("ffmpeg"),
            "-nostdin",
            "-v",
            "error",
            "-framerate",
            "2",
            "-i",
            str(work / "frame%d.png"),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
        timeout=30,
    )
    result = i7_vision.review([dest.name], 60, video_stride=1, roi=[0, 0, 1, 1])
    assert result["frames_reviewed"] == 4 and result["candidate_events"]
    assert result["candidate_events"][0]["first_observed_interval_seconds"] == [60, 120]


def test_full_mcp_registers_new_tools():
    from kiln.tool_schema import get_all_registered_tool_names

    assert {"i7_capture_snapshot", "i7_review_timelapse", "i7_gcode_position"} <= set(get_all_registered_tool_names())


def test_irregular_capture_times(work, gc):
    files = _frames(work)
    result = i7_vision.review(files, 60, gcode=gc.name, roi=[0, 0, 1, 1], capture_elapsed_seconds=[80, 122, 201, 283])
    assert result["clock_source"] == "recorded_elapsed_seconds"
    assert result["candidate_events"][0]["first_observed_interval_seconds"] == [122, 201]
    with pytest.raises(ValueError, match="strictly increasing"):
        i7_vision.review(files, 60, capture_elapsed_seconds=[80, 122, 121, 283])
