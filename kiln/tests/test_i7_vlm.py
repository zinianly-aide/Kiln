"""Offline VLM contract, conservative results and workspace boundaries."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from kiln import i7_vlm


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv("KILN_I7_WORKSPACE", str(tmp_path))
    cli = tmp_path / "llama-mtmd-cli"
    cli.write_text("mock")
    cli.chmod(0o700)
    model = tmp_path / "model.gguf"
    model.write_bytes(b"GGUF" + b"model")
    proj = tmp_path / "proj.gguf"
    proj.write_bytes(b"GGUF" + b"proj")
    monkeypatch.setenv("KILN_I7_VLM_CLI", str(cli))
    monkeypatch.setenv("KILN_I7_VLM_MODEL", str(model))
    monkeypatch.setenv("KILN_I7_VLM_MMPROJ", str(proj))
    im = np.tile(np.linspace(45, 190, 200, dtype=np.uint8), (120, 1))
    Image.fromarray(im).save(tmp_path / "clear.png")
    Image.new("L", (200, 120)).save(tmp_path / "dark.png")
    return tmp_path


def _mock(monkeypatch, output, returncode=0):
    def run(command, **kwargs):
        assert kwargs["timeout"] == 90
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert not any("http://" in x or "https://" in x for x in command)
        with Image.open(command[command.index("--image") + 1]) as image:
            # Only the operator-selected cropped region reaches the model.
            assert image.width <= 200 and image.height < 120
        schema = json.loads(Path(command[command.index("-jf") + 1]).read_text())
        assert schema["additionalProperties"] is False
        return subprocess.CompletedProcess(command, returncode, stdout=output, stderr="")

    monkeypatch.setattr(i7_vlm.run_program, "run", run)


def test_doctor_and_uncertain_override(work, monkeypatch):
    assert i7_vlm.doctor()["configured"]
    _mock(monkeypatch, '{"visibility":"unclear","observation":"no_obvious_issue"}')
    report = i7_vlm.review(["clear.png"])
    assert report["model_inferences"] == 1 and report["uncertain_count"] == 1
    assert report["frames"][0]["observation"] == "uncertain"
    assert report["printer_commands_sent"] is False


def test_candidate_and_layer_mapping(work, monkeypatch):
    _mock(monkeypatch, '{"visibility":"usable","observation":"loose_filament"}')
    path = work / "job.gcode"
    path.write_text(
        "; estimated printing time (normal mode) = 10m\nM73 P0 R10\n;LAYER_CHANGE\nM73 P10 R9\n;LAYER_CHANGE\nM73 P20 R8\n;LAYER_CHANGE\nM73 P100 R0\n"
    )
    with pytest.raises(ValueError, match="confirmed matching"):
        i7_vlm.review(["clear.png"], gcode=path.name, capture_elapsed_seconds=[120])
    r = i7_vlm.review(["clear.png"], gcode=path.name, capture_elapsed_seconds=[120], same_gcode_confirmed=True)
    assert r["candidate_count"] == 1
    assert r["frames"][0]["layer_mapping"]["mapping"] == "estimated_m73_percent"


@pytest.mark.parametrize(
    "output",
    [
        "",
        "{}",
        "not json",
        '{"visibility":"usable","observation":"made_up"}',
        '{"visibility":"usable","observation":"no_obvious_issue","action":"restart"}',
    ],
)
def test_bad_model_results_are_unknown(work, monkeypatch, output):
    _mock(monkeypatch, output)
    r = i7_vlm.review(["clear.png"])
    assert r["frames"][0]["status"] == "inference_unavailable"
    assert r["frames"][0]["observation"] == "uncertain"


def test_bad_quality_skips_model(work, monkeypatch):
    def no_call(*a, **k):
        pytest.fail("Poor quality must not call the VLM")

    monkeypatch.setattr(i7_vlm.run_program, "run", no_call)
    r = i7_vlm.review(["dark.png"])
    assert r["frames"][0]["status"] == "quality_rejected"
    assert r["model_inferences"] == 0 and r["uncertain_count"] == 1


def test_rejects_untrusted_inputs(work, monkeypatch):
    with pytest.raises((ValueError, OSError)):
        i7_vlm.review(["../outside.jpg"])
    with pytest.raises(ValueError, match="1-3"):
        i7_vlm.review(["clear.png"] * 4)
    monkeypatch.delenv("KILN_I7_VLM_MODEL")
    assert not i7_vlm.doctor()["configured"]
    with pytest.raises(ValueError, match="GGUF"):
        i7_vlm.review(["clear.png"])


def test_registry():
    from kiln.tool_schema import get_all_registered_tool_names

    assert {"i7_vlm_doctor", "i7_vlm_review"} <= set(get_all_registered_tool_names())
