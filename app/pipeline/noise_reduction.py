"""Per-speaker NR settings and conservative, deterministic speech/noise analysis."""
from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Callable

import numpy as np

from . import analysis, ffmpeg
from .vad import MODEL_VERSION, SileroVAD, VADError

PROCESSING_VERSION = f"nr-v2-safety|{MODEL_VERSION}|8k|gap40,25,15|gs5"
DEFAULT_NR = {"mode": "auto", "reduction_db": 3.0, "track_noise": False}
SPEAKERS = ("speaker_a", "speaker_b", "speaker_c")
SR = 8000
WINDOW = SR // 2
GUARD = int(0.2 * SR)


def is_modern(params: dict) -> bool:
    return "nr_default" in params or bool(params.get("nr_by_speaker"))


def _validate_setting(setting: object, name: str) -> None:
    if not isinstance(setting, dict) or set(setting) != set(DEFAULT_NR):
        raise ValueError(f"{name} は mode・reduction_db・track_noise を指定してください")
    if setting["mode"] not in ("auto", "manual", "off"):
        raise ValueError(f"{name}: mode は auto・manual・off から選んでください")
    value = setting["reduction_db"]
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not (value == 0 or 0.1 <= value <= 12)):
        raise ValueError(f"{name}: 除去量は0、または0.1〜12dBで指定してください")
    if not isinstance(setting["track_noise"], bool):
        raise ValueError(f"{name}: track_noise は真偽値で指定してください")


def merge_params(saved: dict, patch: object) -> dict:
    """Merge a Cleanup patch without losing other speakers or legacy defaults."""
    if patch is not None and not isinstance(patch, dict):
        raise ValueError("Cleanupのparamsはオブジェクトで指定してください")
    patch = patch or {}
    result = copy.deepcopy(saved)
    for key, value in patch.items():
        if key not in ("nr_default", "nr_by_speaker"):
            result[key] = copy.deepcopy(value)
    # Resolve the shared default first, independently of JSON key order.
    if "nr_default" in patch:
        if not isinstance(patch["nr_default"], dict):
            raise ValueError("nr_defaultはオブジェクトで指定してください")
        result["nr_default"] = {**result.get("nr_default", DEFAULT_NR), **patch["nr_default"]}
    if "nr_default" in result:
        _validate_setting(result["nr_default"], "共通NR設定")
    if "nr_by_speaker" in patch:
        if not isinstance(patch["nr_by_speaker"], dict):
            raise ValueError("nr_by_speakerはオブジェクトで指定してください")
        overrides = result.setdefault("nr_by_speaker", {})
        for role, setting in patch["nr_by_speaker"].items():
            if role not in SPEAKERS:
                raise ValueError(f"不明な話者: {role}")
            if not isinstance(setting, dict):
                raise ValueError(f"{role} のNR設定はオブジェクトで指定してください")
            base = overrides.get(role) or resolve_setting(result, role)
            overrides[role] = {**{k: base[k] for k in DEFAULT_NR}, **setting}
    overrides = result.get("nr_by_speaker", {})
    if not isinstance(overrides, dict) or any(r not in SPEAKERS for r in overrides):
        raise ValueError("nr_by_speakerには話者A/B/Cの設定を指定してください")
    for role, setting in overrides.items():
        _validate_setting(setting, role)
    # Validate legacy values too, before a worker can remove previous artifacts.
    for key, low, high in (("nr_max_db", 0, 97), ("highpass_hz", 1, 3999),
                           ("gate_range_db", -120, 0), ("target_lufs", -70, 0),
                           ("deess_intensity", 0, 1)):
        if key in result:
            value = result[key]
            if (isinstance(value, bool) or not isinstance(value, (int, float))
                    or not math.isfinite(value) or not low <= value <= high):
                raise ValueError(f"{key} は{low}〜{high}の有限な数値で指定してください")
    if "declick_enabled" in result and not isinstance(result["declick_enabled"], bool):
        raise ValueError("declick_enabledは真偽値で指定してください")
    from .gain import GainPolicy, finite_setting
    for role in SPEAKERS:
        GainPolicy.from_params(result, role)
    finite_setting(result["highpass_hz"], "highpass_hz", 20, 200)
    modes = ("legacy", "off", "auto", "light", "medium")
    if result.get("denoise_mode", "legacy") not in modes:
        raise ValueError("ノイズ除去モードが不正です")
    track_modes = result.get("track_denoise_mode", {})
    if not isinstance(track_modes, dict) or any(role not in SPEAKERS or mode not in modes for role, mode in track_modes.items()):
        raise ValueError("話者別ノイズ除去設定が不正です")
    if not isinstance(result.get("speech_band_protection", True), bool):
        raise ValueError("音声帯域保護は真偽値で指定してください")
    from .cleanup_edits import mute_regions
    mute_regions(result)
    return result


def resolve_setting(params: dict, role: str) -> dict:
    setting = params.get("nr_by_speaker", {}).get(role, params.get("nr_default"))
    if setting is None:
        return {"mode": "manual", "reduction_db": min(float(params["nr_max_db"]), 12.0),
                "track_noise": True, "legacy": True}
    return {**setting, "legacy": False}


def recorded_range(doc: dict, role: str, duration_s: float) -> tuple[float, float] | None:
    """Actual recorded interval on Cleanup's timeline; exclude Sync's synthetic padding."""
    try:
        sync = doc["stages"]["sync"]["report"]
        length = doc["stages"]["ingest"]["report"]["tracks"][role]["duration_s"]
        offset = sync["offsets_ms"][role] / 1000
        tempo = 1 + sync["drift_ppm"][role] * 1e-6 if sync["drift_corrected"][role] else 1.0
        if tempo <= 0 or length <= 0:
            return None
        program_s = sync["program_length_samples"] / 48000
        trim_start, trim_end = 0.0, program_s
        if "trim" in doc["stage_order"]:
            trim = doc["stages"]["trim"]["report"]
            trim_start, trim_end = trim["start_sample"] / 48000, trim["end_sample"] / 48000
        # Match correction_filters' applied sample rounding, not an unapplied drift estimate.
        shift = math.copysign(round(abs(offset / tempo) * 48000), offset) / 48000
        start = max(0.0, -shift, trim_start) - trim_start + 0.2
        end = min(program_s, length / tempo - shift, trim_end) - trim_start - 0.2
        start, end = max(0.0, start), min(duration_s, end)
        return (start, end) if all(map(math.isfinite, (start, end))) and end > start else None
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def recommend(speech_db: float | None, noise_db: float | None,
              speech_s: float, noise_s: float, spread_db: float | None) -> dict:
    gap = None if speech_db is None or noise_db is None else speech_db - noise_db
    if speech_s < 3 or noise_s < 3 or gap is None:
        reduction, confidence, reason = 0.0, "low", "発話・無発話がそれぞれ3秒以上必要です"
    elif spread_db is None or spread_db > 6:
        reduction, confidence, reason = 0.0, "low", "背景ノイズの変動が大きいため自動NRを見送りました"
    elif gap < 15:
        reduction, confidence, reason = 0.0, "low", "声とノイズが近く、声を削る可能性があるため自動NRを見送りました"
    elif gap >= 40:
        reduction, confidence, reason = 0.0, "high", "声とノイズのレベル差が40dB以上あるためNRは不要と判断しました"
    elif gap >= 25:
        reduction, confidence, reason = 3.0, "high", "声とノイズのレベル差が25〜40dBのため3dBを適用します"
    else:
        reduction, confidence, reason = 6.0, "high", "安定した背景ノイズを検出し、レベル差が15〜25dBのため6dBを適用します"
    return {"recommended_db": reduction, "confidence": confidence, "reason": reason,
            "speech_db": speech_db, "noise_floor_db": noise_db,
            "level_gap_db": None if gap is None else round(gap, 1),
            "speech_seconds": round(speech_s, 2), "noise_seconds": round(noise_s, 2),
            "noise_spread_db": None if spread_db is None else round(spread_db, 1)}


def analyze_track(src: Path, doc: dict, role: str,
                  vad_factory: Callable | None = None, use_vad: bool = True) -> dict:
    """Bounded audio memory: retain scalar window statistics, never an entire recording."""
    duration = ffmpeg.probe(src)["duration"]
    valid = recorded_range(doc, role, duration)
    warnings: list[str] = []
    vad = None
    if valid and use_vad:
        try:
            vad = (vad_factory or SileroVAD)()
        except VADError as exc:
            warnings.append(str(exc))
    elif use_vad:
        warnings.append("録音範囲を確認できないため自動NRを無効にしました")
    # Keep only the first minute for the existing hum detector (constant audio memory).
    hum_chunks: list[np.ndarray] = []
    hum_count = 0
    carry = np.empty(0, dtype=np.float32)
    window_carry = np.empty(0, dtype=np.float32)
    probabilities: list[float] = []
    levels: list[float] = []
    peaks: list[float] = []
    total = 0
    nonzero = False
    for chunk in ffmpeg.stream_f32(src, rate=SR, chunk_samples=SR * 4):
        nonzero = nonzero or bool(np.any(chunk))
        if hum_count < SR * 60:
            part = chunk[:SR * 60 - hum_count].copy()
            hum_chunks.append(part)
            hum_count += len(part)
        window_data = np.concatenate((window_carry, chunk))
        count = len(window_data) // WINDOW
        if count:
            windows = window_data[:count * WINDOW].reshape(count, WINDOW).astype(np.float64)
            levels.extend((10 * np.log10(np.mean(windows ** 2, axis=1) + 1e-12)).tolist())
            peaks.extend((20 * np.log10(np.max(np.abs(windows), axis=1) + 1e-12)).tolist())
        window_carry = window_data[count * WINDOW:].copy()
        data = np.concatenate((carry, chunk))
        nframes = len(data) // 256
        for index in range(nframes):
            frame = data[index * 256:(index + 1) * 256]
            position = total + index * 256
            if vad is not None and valid and valid[0] * SR <= position < valid[1] * SR:
                try:
                    probabilities.append(vad(frame))
                except VADError as exc:
                    warnings.append(str(exc))
                    vad = None
                    probabilities.append(float("nan"))
            else:
                probabilities.append(float("nan"))
        total += nframes * 256
        carry = data[nframes * 256:].copy()
    values = np.asarray(levels)
    usable = np.ones(len(values), dtype=bool)
    if valid:
        starts = np.arange(len(values)) * 0.5
        usable = (starts >= valid[0]) & (starts + 0.5 <= valid[1])
    quiet = values[usable]
    k = max(3, len(quiet) // 20)
    fallback = float(np.clip(np.median(np.sort(quiet)[:k]), -90, -20)) if len(quiet) else -60.0
    noise, speech = [], []
    probs = np.asarray(probabilities)
    for i, level in enumerate(values):
        if not usable[i] or level <= -90:
            continue
        left, right = max(0, (i * WINDOW - GUARD) // 256), math.ceil(((i + 1) * WINDOW + GUARD) / 256)
        region = probs[left:right]
        if not len(region) or not np.isfinite(region).all():
            continue
        if np.all(region <= 0.1) and peaks[i] - level <= 20:
            noise.append(level)
        if np.all(region >= 0.5):
            speech.append(level)
    noise_db = round(float(np.median(noise)), 1) if noise else None
    speech_db = round(float(np.median(speech)), 1) if speech else None
    spread = float(np.percentile(noise, 90) - np.percentile(noise, 10)) if noise else None
    result = recommend(speech_db, noise_db, len(speech) * 0.5, len(noise) * 0.5, spread)
    if warnings:
        result.update(recommended_db=0.0, confidence="low", reason=warnings[0])
        if vad is None:
            result.update(noise_floor_db=None, speech_db=None, level_gap_db=None)
    if not use_vad:
        result.update(recommended_db=None, confidence=None, reason="ノイズ除去は無効に設定されています")
    result.update(fallback_noise_floor_db=fallback, silent=not nonzero,
                  hum_hz=analysis.detect_hum(np.concatenate(hum_chunks) if hum_chunks else np.empty(0), SR),
                  recorded_range_s=list(valid) if valid else None, warnings=warnings,
                  model_version=MODEL_VERSION if use_vad else None, analysis_version=PROCESSING_VERSION)
    return result
