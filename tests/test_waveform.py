"""Detailed waveform windows must retain timing, peaks, and bounded decoding."""
from __future__ import annotations

import json
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import storage
from app.pipeline import analysis, ffmpeg


@pytest.fixture
def waveform(client, tmp_path):
    pid = client.post("/api/projects", json={"name": "waveform"}).json()["id"]
    directory = storage.stage_dir(pid, "sync")
    directory.mkdir()
    samples = np.zeros(12 * 8000, dtype=np.int16)
    samples[6 * 8000 + 1000] = 28000
    wav = tmp_path / "transient.wav"
    with wave.open(str(wav), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(samples.tobytes())
    source = directory / "speaker_a.flac"
    ffmpeg.run(["-i", str(wav), "-ar", "48000", *ffmpeg.FLAC24, str(source)])
    ffmpeg.run(["-i", str(source), "-c:a", "libopus", "-b:a", "64k",
                str(directory / "preview_speaker_a.opus")])
    (directory / "peaks_speaker_a.json").write_text(json.dumps({"duration": 12, "peaks": [0.855]}))
    return f"/api/projects/{pid}/stages/sync/peaks?name=speaker_a", source


@pytest.fixture
def client(data_dir):
    from app.main import app
    return TestClient(app)


def test_detailed_waveform_retains_transient_location_and_full_view(client, waveform):
    url, _ = waveform
    assert client.get(url).json() == {"duration": 12, "peaks": [0.855]}
    quiet = client.get(url + "&start_s=5&end_s=6")
    assert quiet.status_code == 200
    assert max(quiet.json()["peaks"]) < 0.001
    result = client.get(url + "&start_s=6&end_s=7")
    assert result.status_code == 200
    payload = result.json()
    assert payload["duration"] == 12
    assert payload["start_s"] == 6 and payload["end_s"] == 7
    assert len(payload["peaks"]) == 2400
    assert max(payload["peaks"]) > 0.5
    assert 295 <= np.argmax(payload["peaks"]) <= 305  # 6.125s in a 6–7s window


def test_detailed_waveform_survives_flac_eviction(client, waveform):
    url, source = waveform
    source.unlink()
    result = client.get(url + "&start_s=6&end_s=7")
    assert result.status_code == 200
    assert max(result.json()["peaks"]) > 0.1
    (source.parent / "preview_speaker_a.opus").unlink()
    assert client.get(url + "&start_s=6&end_s=7").status_code == 404
    assert client.get(url).status_code == 200


@pytest.mark.parametrize("query", [
    "&start_s=0", "&end_s=1", "&start_s=-1&end_s=1",
    "&start_s=2&end_s=2", "&start_s=3&end_s=2", "&start_s=0&end_s=121",
    "&start_s=11&end_s=13", "&start_s=nan&end_s=1", "&start_s=0&end_s=inf",
])
def test_reject_invalid_detail_queries(client, waveform, query):
    url, _ = waveform
    assert client.get(url + query).status_code == 422


def test_waveform_window_validation_keeps_name_and_stage_checks(client, waveform):
    url, _ = waveform
    assert client.get(url.replace("speaker_a", "..") + "&start_s=0&end_s=1").status_code == 404
    assert client.get(url.replace("/sync/", "/unknown/") + "&start_s=0&end_s=1").status_code == 404


def test_zoom_decodes_only_requested_interval_and_keeps_bin_tails(monkeypatch):
    calls = []
    def decode(path, **kwargs):
        calls.append((path, kwargs))
        return np.array([.1, -.8, .2, .7, .3, .9, .4, .6, .1, .2], dtype=np.float32)
    monkeypatch.setattr(ffmpeg, "decode_f32", decode)
    assert analysis.compute_peak_range("hour-long.flac", 3600, 3600.25, 4) == [.8, .7, .9, .6]
    assert calls == [("hour-long.flac", {"rate": 8000, "start": 3600, "duration": .25})]
    with pytest.raises(ValueError):
        analysis.compute_peak_range("hour-long.flac", 0, 121)
    assert len(calls) == 1
