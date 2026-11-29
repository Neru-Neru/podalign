from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from app import project as prj, runner, storage
from app.pipeline import ffmpeg, noise_reduction as nr, s2_cleanup
from app.pipeline.base import StageContext
from app.pipeline.vad import SileroVAD, VADError


def timeline(length=20.0, offset=0.0, padding=0.0, drift=0.0, corrected=False, trim=None):
    program = length - offset + padding
    stages = {
        "ingest": {"report": {"tracks": {"speaker_a": {"duration_s": length}}}},
        "sync": {"report": {"offsets_ms": {"speaker_a": offset * 1000},
                            "drift_ppm": {"speaker_a": drift},
                            "drift_corrected": {"speaker_a": corrected},
                            "program_length_samples": round(program * 48000)}},
    }
    if trim:
        stages["trim"] = {"report": {"start_sample": round(trim[0] * 48000),
                                     "end_sample": round(trim[1] * 48000)}}
    return {"stage_order": list(stages), "stages": stages}


def test_model_cpu_smoke_and_independent_state():
    first, second = SileroVAD(), SileroVAD()
    frame = np.zeros(256, dtype=np.float32)
    expected = first(frame)
    for _ in range(12):
        first(np.ones(256, dtype=np.float32) * 0.1)
    assert second(frame) == pytest.approx(expected, abs=1e-7)
    assert first.session.get_providers() == ["CPUExecutionProvider"]
    assert "torch" not in __import__("sys").modules


def test_model_checksum_rejected(tmp_path, monkeypatch):
    from app.pipeline import vad
    (tmp_path / "silero_vad.onnx").write_bytes(b"damaged model")
    (tmp_path / "silero_vad.json").write_text(json.dumps({"version": vad.MODEL_VERSION, "sha256": "wrong"}))
    monkeypatch.setattr(vad, "MODEL_DIR", tmp_path)
    with pytest.raises(VADError, match="SHA-256"):
        SileroVAD()


@pytest.mark.parametrize("gap,amount", [(45, 0), (40, 0), (39.9, 3), (25, 3), (24.9, 6), (15, 6), (14.9, 0)])
def test_recommendation_boundaries(gap, amount):
    assert nr.recommend(-20, -20 - gap, 5, 5, 2)["recommended_db"] == amount


@pytest.mark.parametrize("speech,noise,spread", [(2.9, 5, 1), (5, 2.9, 1), (5, 5, 6.01)])
def test_insufficient_or_variable_noise_is_bypassed(speech, noise, spread):
    result = nr.recommend(-20, -45, speech, noise, spread)
    assert result["recommended_db"] == 0
    assert result["confidence"] == "low"


@pytest.mark.parametrize("offset", [-3.123, 0, 2.456])
@pytest.mark.parametrize("corrected", [False, True])
def test_recorded_range_uses_applied_drift_and_trim(offset, corrected):
    doc = timeline(length=100, offset=offset, padding=10, drift=100, corrected=corrected, trim=(1, 95))
    tempo = 1.0001 if corrected else 1
    shift = np.copysign(round(abs(offset / tempo) * 48000), offset) / 48000
    actual = nr.recorded_range(doc, "speaker_a", 94)
    assert actual == pytest.approx((max(0, -shift, 1) - 1 + 0.2, min(100 / tempo - shift, 95) - 1 - 0.2))


class LevelVAD:
    def __call__(self, frame):
        return 0.99 if np.sqrt(np.mean(frame ** 2)) > 0.03 else 0.01


def signal(noise_db=-50):
    t = np.arange(20 * 8000) / 8000
    rms = np.where((t >= 6) & (t < 14), 0.1, 10 ** (noise_db / 20))
    return (np.sin(2 * np.pi * 271 * t) * np.sqrt(2) * rms).astype(np.float32)


def analyze_samples(monkeypatch, samples, doc, factory=LevelVAD):
    monkeypatch.setattr(ffmpeg, "probe", lambda _: {"duration": len(samples) / 8000})
    monkeypatch.setattr(ffmpeg, "stream_f32", lambda *a, **k: (
        samples[i:i + 12345] for i in range(0, len(samples), 12345)))
    return nr.analyze_track(Path("unused.flac"), doc, "speaker_a", factory)


@pytest.mark.parametrize("noise_db,amount", [(-65, 0), (-50, 3), (-40, 6)])
def test_streaming_analysis_and_synthetic_padding(monkeypatch, noise_db, amount):
    samples = signal(noise_db)
    original = analyze_samples(monkeypatch, samples, timeline())
    padded = np.concatenate((np.zeros(5 * 8000), samples, np.zeros(8 * 8000))).astype(np.float32)
    with_padding = analyze_samples(monkeypatch, padded, timeline(offset=-5, padding=8))
    for key in ("noise_floor_db", "speech_db", "level_gap_db", "recommended_db"):
        assert with_padding[key] == original[key]
    assert original["recommended_db"] == amount


def test_silence_short_audio_and_model_failure(monkeypatch):
    silent = analyze_samples(monkeypatch, np.zeros(8000 * 5, dtype=np.float32), timeline(length=5))
    assert silent["silent"] and silent["recommended_db"] == 0
    short = analyze_samples(monkeypatch, signal()[:8000], timeline(length=1))
    assert short["recommended_db"] == 0

    def broken():
        raise VADError("test model failure")

    result = analyze_samples(monkeypatch, signal(), timeline(), broken)
    assert result["recommended_db"] == 0
    assert result["confidence"] == "low" and result["warnings"] == ["test model failure"]
    missing = analyze_samples(monkeypatch, signal(), {"stages": {}})
    assert missing["recommended_db"] == 0 and missing["recorded_range_s"] is None


def test_off_does_not_load_vad(monkeypatch):
    monkeypatch.setattr(nr, "SileroVAD", lambda: pytest.fail("NR off loaded a model"))
    samples = signal()
    monkeypatch.setattr(ffmpeg, "probe", lambda _: {"duration": 20})
    monkeypatch.setattr(ffmpeg, "stream_f32", lambda *a, **k: iter([samples]))
    result = nr.analyze_track(Path("unused.flac"), timeline(), "speaker_a", use_vad=False)
    assert not result["warnings"] and result["recommended_db"] is None
    assert result["model_version"] is None


def test_inference_failure_cannot_reuse_partial_estimate(monkeypatch):
    class BrokenVAD:
        def __init__(self):
            self.calls = 0

        def __call__(self, frame):
            self.calls += 1
            if self.calls > 200:
                raise VADError("inference failed")
            return 0.01

    result = analyze_samples(monkeypatch, signal(), timeline(), BrokenVAD)
    assert result["recommended_db"] == 0 and result["noise_floor_db"] is None
    assert result["warnings"] == ["inference failed"]


def legacy_params():
    params = copy.deepcopy(prj.DEFAULT_PARAMS["cleanup"])
    params.pop("nr_default")
    params.pop("nr_by_speaker")
    params.pop("declick_enabled", None)
    params.pop("mute_regions", None)
    return params


def test_legacy_chain_and_partial_per_speaker_merge():
    old = legacy_params()
    assert s2_cleanup.build_chain(old, -52, None, False) == (
        "highpass=f=80:p=2,afftdn=nr=12.0:nf=-52.0:tn=1,"
        "deesser=i=0.3:m=0.5:f=0.5,agate=threshold=-46.0dB:range=-12.0dB:attack=10:release=250")
    changed = nr.merge_params(old, {"nr_by_speaker": {"speaker_b": {"mode": "off"}}})
    assert nr.resolve_setting(changed, "speaker_a")["legacy"]
    assert nr.resolve_setting(changed, "speaker_b")["mode"] == "off"
    assert old == legacy_params()
    merged = nr.merge_params(changed, {"nr_by_speaker": {"speaker_a": {"mode": "manual", "reduction_db": 3}}})
    assert merged["nr_by_speaker"]["speaker_b"]["mode"] == "off"
    assert nr.resolve_setting(merged, "speaker_a")["reduction_db"] == 3
    patch = {"nr_by_speaker": {"speaker_b": {"mode": "manual"}},
             "nr_default": {"reduction_db": 5}}
    assert nr.merge_params(old, patch) == nr.merge_params(old, dict(reversed(list(patch.items()))))


@pytest.mark.parametrize("patch", [[], {"nr_by_speaker": []}, {"nr_default": None},
    {"nr_by_speaker": {"reference": {}}}, {"nr_by_speaker": {"speaker_a": 3}},
    {"nr_default": {"mode": "bad"}}, {"nr_default": {"reduction_db": True}},
    {"nr_default": {"reduction_db": -1}}, {"nr_default": {"reduction_db": 12.1}},
    {"nr_default": {"reduction_db": 0.01}}, {"nr_default": {"reduction_db": float("nan")}},
    {"nr_default": {"track_noise": 1}}, {"nr_default": {"unexpected": True}},
    {"nr_default": [], "nr_by_speaker": {"speaker_a": {}}}])
def test_reject_invalid_settings(patch):
    with pytest.raises(ValueError):
        nr.merge_params(prj.DEFAULT_PARAMS["cleanup"], patch)


def ready_project():
    doc = prj.create_project("cleanup test")
    for role in ("speaker_a", "speaker_b", "reference", "jingle", "bgm"):
        doc["assets"][role] = {"status": "ready", "path": f"assets/{role}.flac", "sha256": role, "bytes": 1}
    fps = prj.expected_fingerprints(doc)
    for stage in doc["stage_order"]:
        doc["stages"][stage].update(status="approved", input_fingerprint=fps[stage])
    return doc


def test_legacy_fingerprint_unchanged_and_modern_version_stales(data_dir, monkeypatch):
    doc = ready_project()
    doc["stages"]["cleanup"]["params"] = legacy_params()
    previous = None
    seed = prj.canonical_json({r: doc["assets"][r]["sha256"] for r in prj.asset_roles(doc)})
    for stage in doc["stage_order"]:
        params = prj.canonical_json(doc["stages"][stage]["params"])
        previous = hashlib.sha256(f"{stage}|{seed if previous is None else previous}|{params}".encode()).hexdigest()
        assert prj.expected_fingerprints(doc)[stage] == "sha256:" + previous
    doc = ready_project()
    monkeypatch.setattr(nr, "PROCESSING_VERSION", "next-model-and-rule")
    statuses = prj.effective_status(doc)
    assert all(statuses[s] == "approved" for s in ("ingest", "sync", "trim"))
    assert all(statuses[s] == "stale" for s in ("cleanup", "dynamics", "mix", "master", "export"))


def test_invalid_run_keeps_state_and_artifacts(data_dir):
    doc = ready_project()
    pid = doc["id"]
    prj._write(pid, doc)
    directory = storage.stage_dir(pid, "cleanup")
    directory.mkdir()
    kept = directory / "preview_speaker_a.opus"
    kept.write_bytes(b"previous audio")
    with pytest.raises(runner.NotRunnable):
        runner.start(pid, "cleanup", {"nr_by_speaker": {"speaker_a": {"mode": "bad"}}})
    assert prj.load(pid) == doc
    assert kept.read_bytes() == b"previous audio"
    assert not runner._busy.locked()


def test_cleanup_api_validation_and_noise_preview(data_dir):
    from fastapi.testclient import TestClient
    from app.main import app
    doc = ready_project()
    pid = doc["id"]
    prj._write(pid, doc)
    directory = storage.stage_dir(pid, "cleanup")
    directory.mkdir()
    (directory / "preview_speaker_a_noise.opus").write_bytes(b"preview")
    with TestClient(app) as client:
        url = f"/api/projects/{pid}/stages/cleanup"
        assert client.post(url + "/run", json={"params": {"nr_default": {"reduction_db": 13}}}).status_code == 422
        assert client.post(url + "/run", json={"params": []}).status_code == 422
        response = client.get(url + "/preview?name=speaker_a_noise&v=new")
        assert response.status_code == 200 and response.content == b"preview"
        assert client.get(url + "/preview?name=../project").status_code == 404
    assert prj.load(pid) == doc


@pytest.fixture
def cleanup_context(data_dir):
    doc = ready_project()
    pid = doc["id"]
    doc["stages"]["ingest"]["report"] = {"tracks": {
        r: {"duration_s": 8, "needs_declip": False} for r in ("speaker_a", "speaker_b")}}
    doc["stages"]["sync"]["report"] = {
        "offsets_ms": {r: 0 for r in ("speaker_a", "speaker_b")},
        "drift_ppm": {r: 0 for r in ("speaker_a", "speaker_b")},
        "drift_corrected": {r: False for r in ("speaker_a", "speaker_b")},
        "program_length_samples": 8 * 48000}
    doc["stages"]["trim"]["report"] = {"start_sample": 0, "end_sample": 8 * 48000}
    prj._write(pid, doc)
    source_dir = storage.stage_dir(pid, "trim")
    source_dir.mkdir()
    for role in ("speaker_a", "speaker_b"):
        ffmpeg.run(["-f", "lavfi", "-i", "sine=frequency=271:duration=8", "-ar", "48000",
                    *ffmpeg.FLAC24, str(source_dir / f"{role}.flac")])
    return StageContext(pid, "cleanup", doc)


def test_cleanup_manual_off_removed_audio_and_rerun(cleanup_context, monkeypatch):
    ctx = cleanup_context
    params = nr.merge_params(ctx.doc["stages"]["cleanup"]["params"], {"nr_by_speaker": {
        "speaker_a": {"mode": "manual", "reduction_db": 3}, "speaker_b": {"mode": "off"}}})
    monkeypatch.setattr(ffmpeg, "afftdn_options", lambda: frozenset())
    report = s2_cleanup.run(ctx, params)
    first, second = report["tracks"]["speaker_a"], report["tracks"]["speaker_b"]
    assert first["nr_db"] == 3 and first["gain_smooth"] == 0
    assert any("gs" in w for w in report["warnings"])
    assert "afftdn" not in second["filter_chain"] and second["noise_preview"] is None
    assert (ctx.out_dir / "preview_speaker_a_noise.opus").exists()
    assert not (ctx.out_dir / "preview_speaker_b_noise.opus").exists()
    assert not list(ctx.out_dir.glob("_*.flac"))
    for name in ("speaker_a.flac", "speaker_b.flac", "preview_speaker_a_noise.opus"):
        assert ffmpeg.probe(ctx.out_dir / name)["duration"] == pytest.approx(8, abs=0.02)
        assert len(ffmpeg.decode_f32(ctx.out_dir / name, rate=48000)) == 8 * 48000
    with prj.update(ctx.project_id) as doc:
        doc["stages"]["cleanup"]["params"] = nr.merge_params(params, {"nr_by_speaker": {
            "speaker_a": {"mode": "manual", "reduction_db": 0}}})
    runner._execute(ctx.project_id, "cleanup", regenerate=False)
    assert not (ctx.out_dir / "preview_speaker_a_noise.opus").exists()
    # Evict Cleanup's intermediate files, keeping its previews and upstream audio.
    for path in storage.evictable_flacs(ctx.project_id, "cleanup"):
        path.unlink()
    assert (ctx.out_dir / "preview_speaker_a.opus").exists()
    runner._execute(ctx.project_id, "cleanup", regenerate=True)
    assert prj.load(ctx.project_id)["stages"]["cleanup"]["report"]["tracks"]["speaker_a"]["nr_db"] == 0


def test_silent_cleanup_does_not_amplify(cleanup_context):
    ctx = cleanup_context
    ffmpeg.run(["-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono", "-t", "8",
                *ffmpeg.FLAC24, str(ctx.upstream_dir("trim") / "speaker_a.flac")])
    report = s2_cleanup._process(ctx, "speaker_a", ctx.doc["stages"]["cleanup"]["params"])
    assert report["nr_db"] == 0 and report["align_gain_db"] == 0
    assert report["loudness_before_gain"] is None and report["noise_preview"] is None
    assert not np.any(ffmpeg.decode_f32(ctx.out_dir / "speaker_a.flac", rate=8000))


def test_auto_applies_recommendation_and_model_failure_keeps_manual(cleanup_context, monkeypatch):
    ctx = cleanup_context
    source = ctx.upstream_dir("trim") / "speaker_a.flac"
    raw = source.with_suffix(".f32")
    raw.write_bytes(signal(-40).tobytes())
    ffmpeg.run(["-f", "f32le", "-ar", "8000", "-ac", "1", "-i", str(raw), "-ar", "48000",
                *ffmpeg.FLAC24, str(source)])
    raw.unlink()
    ctx.doc["stages"]["ingest"]["report"]["tracks"]["speaker_a"]["duration_s"] = 20
    ctx.doc["stages"]["sync"]["report"]["program_length_samples"] = 20 * 48000
    ctx.doc["stages"]["trim"]["report"]["end_sample"] = 20 * 48000
    monkeypatch.setattr(nr, "SileroVAD", LevelVAD)
    params = ctx.doc["stages"]["cleanup"]["params"]
    result = s2_cleanup._process(ctx, "speaker_a", params)
    assert result["nr_mode"] == "auto" and result["nr_db"] == result["recommended_db"] == 6
    assert result["confidence"] == "high" and result["noise_preview"]

    def broken():
        raise VADError("missing model")

    monkeypatch.setattr(nr, "SileroVAD", broken)
    manual = nr.merge_params(params, {"nr_by_speaker": {"speaker_a": {"mode": "manual", "reduction_db": 3}}})
    result = s2_cleanup._process(ctx, "speaker_a", manual)
    assert result["nr_db"] == 3 and result["recommended_db"] == 0
    assert "missing model" in result["warnings"]


@pytest.mark.parametrize("patch", [
    {"declick_enabled": 1}, {"mute_regions": None}, {"mute_regions": []},
    {"max_gain_db": -1}, {"track_max_gain_db": {"speaker_a": -1}},
    {"highpass_hz": 201}, {"denoise_mode": "invalid"},
    {"track_denoise_mode": {"reference": "auto"}}, {"speech_band_protection": 1},
    {"mute_regions": {"reference": []}}, {"mute_regions": {"speaker_a": "bad"}},
    {"mute_regions": {"speaker_a": [{"start_s": 2, "end_s": 1}]}},
    {"mute_regions": {"speaker_a": [{"start_s": -1, "end_s": 1}]}},
    {"mute_regions": {"speaker_a": [{"start_s": True, "end_s": 1}]}},
    {"mute_regions": {"speaker_a": [{"start_s": 0, "end_s": float("inf")}]}},
    {"mute_regions": {"speaker_a": [{"start_s": 0, "end_s": 1e308}]}},
    {"mute_regions": {"speaker_a": [{"start_s": 0, "end_s": 0.1 / 48000}]}},
    {"mute_regions": {"speaker_a": [{"start_s": 0, "end_s": 1, "extra": 1}]}},
    {"mute_regions": {"speaker_a": [{"start_s": 0, "end_s": 1}] * 101}},
])
def test_reject_invalid_manual_edits(patch):
    with pytest.raises(ValueError):
        nr.merge_params(prj.DEFAULT_PARAMS["cleanup"], patch)


def test_mute_validation_keeps_previous_run(data_dir):
    doc = ready_project()
    doc["stages"]["trim"]["report"] = {"start_sample": 0, "end_sample": 8 * 48000}
    prj._write(doc["id"], doc)
    directory = storage.stage_dir(doc["id"], "cleanup")
    directory.mkdir()
    kept = directory / "speaker_a.flac"
    kept.write_bytes(b"previous audio")
    for role, end in (("speaker_a", 8.1), ("speaker_c", 1)):
        with pytest.raises(runner.NotRunnable):
            runner.start(doc["id"], "cleanup", {"mute_regions": {role: [{"start_s": 0, "end_s": end}]}})
        assert prj.load(doc["id"]) == doc
        assert kept.read_bytes() == b"previous audio"
        assert not runner._busy.locked()


def test_manual_silence_is_exact_and_preserves_other_audio(cleanup_context):
    ctx = cleanup_context
    params = nr.merge_params(ctx.doc["stages"]["cleanup"]["params"], {"nr_default": {"mode": "off"}})
    s2_cleanup.run(ctx, params)
    original = {role: ffmpeg.decode_f32(ctx.out_dir / f"{role}.flac", rate=48000)
                for role in ctx.speakers}
    # Overlaps are merged, and the left/right boundary samples are checked explicitly.
    edited = nr.merge_params(params, {"mute_regions": {"speaker_a": [
        {"start_s": 1 + 1 / 48000, "end_s": 2},
        {"start_s": 1.5, "end_s": 3},
        {"start_s": 7, "end_s": 8},
    ]}})
    report = s2_cleanup.run(ctx, edited)
    result = ffmpeg.decode_f32(ctx.out_dir / "speaker_a.flac", rate=48000)
    expected = original["speaker_a"].copy()
    expected[48001:144000] = 0
    expected[336000:384000] = 0
    assert len(result) == 8 * 48000
    np.testing.assert_array_equal(result, expected)
    np.testing.assert_array_equal(ffmpeg.decode_f32(ctx.out_dir / "speaker_b.flac", rate=48000), original["speaker_b"])
    assert report["tracks"]["speaker_a"]["mute_regions"] == [
        {"start_s": 48001 / 48000, "end_s": 3}, {"start_s": 7, "end_s": 8}]
    # Clearing the edit list restores the original samples on rerun.
    restored = nr.merge_params(edited, {"mute_regions": {"speaker_a": []}})
    s2_cleanup._process(ctx, "speaker_a", restored)
    np.testing.assert_array_equal(ffmpeg.decode_f32(ctx.out_dir / "speaker_a.flac", rate=48000), original["speaker_a"])


def test_declick_suppresses_transients_without_clipping(tmp_path):
    samples = np.sin(2 * np.pi * 271 * np.arange(48000) / 48000).astype(np.float32) * 0.05
    for position in range(4800, 44000, 4800):
        samples[position] += 0.6
    source = tmp_path / "clicks.f32"
    output = tmp_path / "cleaned.f32"
    source.write_bytes(samples.tobytes())
    params = prj.DEFAULT_PARAMS["cleanup"]
    before, _, _ = s2_cleanup.filter_parts(params, -60, None, False, nr.DEFAULT_NR, 0)
    ffmpeg.run(["-f", "f32le", "-ar", "48000", "-ac", "1", "-i", str(source),
                "-af", before, "-f", "f32le", str(output)])
    cleaned = np.fromfile(output, dtype=np.float32)
    assert len(cleaned) == len(samples)
    assert np.max(np.abs(cleaned[4000:-4000])) < 0.1
    assert np.sqrt(np.mean(cleaned[1000:4000] ** 2)) > 0.02
    disabled = {**params, "declick_enabled": False}
    assert "adeclick" not in s2_cleanup.filter_parts(disabled, -60, None, False, nr.DEFAULT_NR, 0)[0]
    assert "adeclip" not in before
