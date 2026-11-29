"""Stage 3 — per-speaker Cleanup with conservative NR and removed-noise previews."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import analysis, ffmpeg, noise_reduction as nr
from .base import PREVIEW_BITRATE_CLEANUP, StageContext
from .cleanup_edits import mute_filter, mute_regions
from .gain import GainPolicy, choose_gain, finite_setting
from .denoise import verified_nr
from .voice import bleed_pairs


def filter_parts(params: dict, noise_floor_db: float, hum_hz: int | None,
                 needs_declip: bool, setting: dict, applied_db: float,
                 gain_smooth: int = 0, gate_floor_db: float | None = None) -> tuple[str, str, str]:
    nf = max(-80.0, min(-20.0, noise_floor_db))
    gate_nf = nf if gate_floor_db is None else max(-80.0, min(-20.0, gate_floor_db))
    hp = finite_setting(params["highpass_hz"], "highpass_hz", 20, 200)
    before = [f"highpass=f={hp:g}:p=2"]
    if hum_hz:
        before.extend(f"bandreject=f={hum_hz * k}:w={2 * k}" for k in (1, 2, 3))
    if needs_declip or params.get("declick_enabled", False):
        before.append("adeclick")
    if needs_declip:
        before.append("adeclip")
    denoise = ""
    if applied_db > 0:
        denoise = f"afftdn=nr={applied_db}:nf={nf:.1f}:tn={int(setting['track_noise'])}"
        if gain_smooth:
            denoise += f":gs={gain_smooth}"
    after = (
        f"deesser=i={float(params['deess_intensity'])}:m=0.5:f=0.5,"
        f"agate=threshold={max(-90.0, gate_nf + 6.0):.1f}dB:"
        f"range={float(params['gate_range_db'])}dB:attack=10:release=250"
    )
    return ",".join(before), denoise, after


def build_chain(params: dict, noise_floor_db: float, hum_hz: int | None,
                needs_declip: bool, role: str = "speaker_a", applied_db: float | None = None,
                gain_smooth: int = 0, gate_floor_db: float | None = None) -> str:
    """Use the same filter assembly for legacy and per-speaker settings."""
    setting = nr.resolve_setting(params, role)
    applied = (0 if setting["mode"] == "off" else setting["reduction_db"]) if applied_db is None else applied_db
    return ",".join(p for p in filter_parts(
        params, noise_floor_db, hum_hz, needs_declip, setting, applied, gain_smooth, gate_floor_db
    ) if p)


def _process(ctx: StageContext, role: str, params: dict) -> dict:
    policy = GainPolicy.from_params(params, role)
    input_stage = "trim" if "trim" in ctx.doc["stage_order"] else "sync"
    src = ctx.upstream_dir(input_stage) / f"{role}.flac"
    out = ctx.out_dir / f"{role}.flac"
    setting = nr.resolve_setting(params, role)
    overrides = params.get("track_denoise_mode", {})
    mode = overrides.get(role, params.get("denoise_mode", "legacy"))
    baseline_override = mode != "legacy" or role in overrides
    requested_mode = mode if baseline_override or setting["legacy"] else setting["mode"]
    edits = mute_regions(params, ctx.speakers).get(role, [])
    if edits:
        edits = mute_regions(params, ctx.speakers, round(ffmpeg.probe(src)["duration"] * 48000)).get(role, [])
    ctx.progress(f"cleanup 解析: {role}")
    warnings: list[str] = []
    detail: dict
    if setting["legacy"] or baseline_override:
        # Preserve the old percentile estimate and gate behavior, including GC regeneration.
        x = ffmpeg.decode_f32(src, rate=8000)
        floor = analysis.find_noise_floor(x, 8000)
        hum = analysis.detect_hum(x, 8000)
        silent = not bool(np.any(x))
        detail = {"recommended_db": None, "confidence": None, "reason": "詳細モードの判定を使用します" if baseline_override else "従来の共通設定を維持しています",
                  "speech_db": None, "level_gap_db": None, "noise_seconds": None,
                  "speech_seconds": None, "model_version": None}
        applied = setting["reduction_db"]
        gate_floor = floor
    else:
        detail = nr.analyze_track(src, ctx.doc, role, use_vad=(
            setting["mode"] != "off" and not (setting["mode"] == "manual" and setting["reduction_db"] == 0)
        ))
        warnings.extend(detail.pop("warnings"))
        floor = detail["noise_floor_db"]
        gate_floor = detail["fallback_noise_floor_db"]
        if floor is None:
            floor = gate_floor
        hum, silent = detail["hum_hz"], detail["silent"]
        applied = detail["recommended_db"] if setting["mode"] == "auto" else setting["reduction_db"]
        if setting["mode"] == "off":
            applied = 0.0
        elif setting["mode"] == "auto" and detail["confidence"] == "low":
            if detail["reason"] not in warnings:
                warnings.append(detail["reason"])
    if baseline_override:
        applied = 0.0 if mode == "off" else min(float(params["nr_max_db"]), 12.0)
    if silent:
        applied = 0.0
        warnings.append("完全無音のためNRと音量増幅を行いません")
    smooth = 0
    if applied > 0 and not setting["legacy"] and not baseline_override:
        if "gs" in ffmpeg.afftdn_options():
            smooth = 5
        else:
            warnings.append("このFFmpegはNRの平滑化(gs)に非対応です。FFmpegを更新すると利用できます")
    needs_declip = (
        ctx.doc["stages"]["ingest"]["report"]
        .get("tracks", {}).get(role, {}).get("needs_declip", False)
    )
    chain = build_chain(params, floor, hum, needs_declip, role, applied, smooth, gate_floor)
    filters = chain.split(",")
    idx = next((i for i, f in enumerate(filters) if f.startswith("afftdn=")), len(filters))
    tmp = ctx.out_dir / f"_{role}_pregain.wav"
    noise_tmp = ctx.out_dir / f"_{role}_noise.wav"
    noise_preview = None
    nr_report: dict = {"requested_mode": requested_mode, "nr_db": 0.0, "warnings": [],
                       "quality": {"valid": True, "suspected": False}, "attempts": [], "latency_compensated": False}
    ctx.progress(f"cleanup 適用: {role} (NR {applied:g}dB)")
    if idx == len(filters):
        ffmpeg.run(["-i", str(src), "-af", chain, "-c:a", "pcm_f32le", "-rf64", "auto", str(tmp)])
    else:
        pre_chain = ",".join(filters[:idx]) or "anull"
        post_chain = ",".join(filters[idx + 1:]) or "anull"
        pre, wet = ctx.out_dir / f"_{role}_pre.wav", ctx.out_dir / f"_{role}_nr.wav"
        ffmpeg.run(["-i", str(src), "-af", pre_chain, "-c:a", "pcm_f32le", "-rf64", "auto", str(pre)])
        protection = params.get("speech_band_protection", True)
        if not isinstance(protection, bool):
            raise ValueError("音声帯域保護は真偽値で指定してください")
        # Both schemas share latency compensation, quality retries and float intermediates.
        if baseline_override or setting["legacy"]:
            nr_report = verified_nr(pre, wet, mode, min(float(params["nr_max_db"]), 12.0),
                                    protection if mode != "legacy" else False, noise_db_override=floor if mode == "legacy" else None)
        else:
            nr_report = verified_nr(pre, wet, requested_mode, min(float(params["nr_max_db"]), 12.0), protection, noise_db_override=floor,
                                    amount_override=applied, track_noise=setting["track_noise"], gain_smooth=smooth)
        applied = nr_report["nr_db"]
        warnings.extend(nr_report["warnings"])
        if applied > 0:
            noise_preview = f"{role}_noise"
            ffmpeg.run(["-i", str(pre), "-i", str(wet), "-filter_complex",
                        "[0:a][1:a]amix=inputs=2:weights='1 -1':normalize=0[out]", "-map", "[out]",
                        "-c:a", "pcm_f32le", "-rf64", "auto", str(noise_tmp)])
        pre.unlink()
        ffmpeg.run(["-i", str(wet), "-af", post_chain, "-c:a", "pcm_f32le", "-rf64", "auto", str(tmp)])
        wet.unlink()
    measured = ffmpeg.measure_ebur128(tmp)
    decision = choose_gain(measured["I"], measured["TP"], policy)
    gain_db = decision.applied_gain_db
    ctx.progress(f"cleanup ゲイン整合: {role} ({gain_db:+.1f}dB)")
    # Silence after gain, and verify the delivered file including silence boundaries.
    final_chain = ",".join(p for p in (f"volume={gain_db:.6f}dB", mute_filter(edits)) if p)
    ffmpeg.run(["-i", str(tmp), "-af", final_chain, *ffmpeg.FLAC24, str(out)])
    tmp.unlink()
    final = ffmpeg.measure_ebur128(out)
    if final["TP"] is None and measured["TP"] is not None:
        raise ValueError(f"{role}: Cleanup 出力の True Peak を検証できません")
    if final["TP"] is not None and final["TP"] > policy.peak_ceiling_dbtp + 0.05:
        raise ValueError(f"{role}: Cleanup 出力の True Peak が安全上限を超えました")
    ctx.make_preview(out, role, bitrate=PREVIEW_BITRATE_CLEANUP)
    ctx.make_peaks(out, role)
    if noise_preview:
        ctx.make_preview(noise_tmp, noise_preview, bitrate=PREVIEW_BITRATE_CLEANUP)
        noise_tmp.unlink()
    return {
        **detail,
        "declick_applied": needs_declip or params.get("declick_enabled", False),
        "mute_regions": [{"start_s": first / 48000, "end_s": last / 48000} for first, last in edits],
        "noise_floor_db": round(floor, 1), "hum_hz": hum, "declip_applied": needs_declip,
        "filter_noise_floor_db": round(max(-80.0, min(-20.0, floor)), 1),
        "nr_mode": requested_mode, "nr_db": applied, "requested_nr_db": setting["reduction_db"],
        "noise_estimate_db": nr_report.get("noise_profile_db") if baseline_override else detail.get("noise_floor_db"),
        "track_noise": True if baseline_override or setting["legacy"] else setting["track_noise"], "gain_smooth": smooth, "legacy_nr": setting["legacy"],
        "noise_preview": noise_preview, "loudness_before_gain": measured["I"] if not silent else None,
        "align_gain_db": round(gain_db, 2), "filter_chain": chain, "warnings": warnings,
        "denoise": nr_report, "true_peak_before_gain": measured["TP"], "loudness_after_gain": final["I"],
        "true_peak_after_gain": final["TP"], "requested_gain_db": decision.requested_gain_db,
        "gain_limit_reasons": list(decision.reasons), "gain_policy": policy.report(),
        "applied_gain_db": float(f"{gain_db:.6f}"), "nr_latency_compensated": idx < len(filters),
    }


def run(ctx: StageContext, params: dict) -> dict:
    with ThreadPoolExecutor(max_workers=2) as pool:   # N-4: トラック並列度 2
        results = dict(zip(
            ctx.speakers,
            pool.map(lambda r: _process(ctx, r, params), ctx.speakers),
        ))
    reason_labels = {
        "max_gain": "最大増幅量",
        "peak_headroom": "ピーク上限",
        "below_silence_gate": "無音レベル",
        "loudness_unmeasurable": "音量を測定できません",
    }
    warnings: list[str] = []
    for role, rep in results.items():
        warnings.extend(f"{role}: {w}" for w in rep["warnings"])
        if rep["hum_hz"]:
            warnings.append(f"{role}: {rep['hum_hz']}Hz ハムを検出しノッチ適用")
        if rep["gain_limit_reasons"]:
            reasons = "、".join(reason_labels[reason] for reason in rep["gain_limit_reasons"])
            warnings.append(
                f"{role}: 安全のためゲインを制限 ({reasons})。"
                f"目標 {rep['gain_policy']['target_lufs']} LUFS / "
                f"実測 {rep['loudness_after_gain']} LUFS"
            )
        if abs(rep["align_gain_db"]) > 12:
            warnings.append(
                f"{role}: ラウドネス整合ゲインが {rep['align_gain_db']:+.1f}dB と大きい。素材レベルを確認"
            )
    input_stage = "trim" if "trim" in ctx.doc["stage_order"] else "sync"
    pairs = bleed_pairs({r: ffmpeg.decode_f32(ctx.upstream_dir(input_stage) / f"{r}.flac", rate=8000)
                         for r in ctx.speakers})
    for pair in pairs:
        warnings.append(f"{' / '.join(pair['tracks'])}: マイクかぶり・重複音声・極性の確認が必要です "
                        f"(相関 {pair['correlation']:.2f}、遅延 {pair['lag_ms']:.2f}ms)")
    return {"tracks": results, "bleed_pairs": pairs, "warnings": warnings}
