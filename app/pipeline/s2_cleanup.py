"""Stage 3 — per-speaker Cleanup with conservative NR and removed-noise previews."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import analysis, ffmpeg, noise_reduction as nr
from .base import PREVIEW_BITRATE_CLEANUP, StageContext
from .cleanup_edits import mute_filter, mute_regions


def filter_parts(params: dict, noise_floor_db: float, hum_hz: int | None,
                 needs_declip: bool, setting: dict, applied_db: float,
                 gain_smooth: int = 0, gate_floor_db: float | None = None) -> tuple[str, str, str]:
    nf = max(-80.0, min(-20.0, noise_floor_db))
    gate_nf = nf if gate_floor_db is None else max(-80.0, min(-20.0, gate_floor_db))
    before = [f"highpass=f={int(params['highpass_hz'])}:p=2"]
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
                needs_declip: bool) -> str:
    """Compatibility helper: old settings still produce the original filter chain."""
    setting = nr.resolve_setting(params, "speaker_a")
    applied = 0 if setting["mode"] == "off" else setting["reduction_db"]
    return ",".join(p for p in filter_parts(
        params, noise_floor_db, hum_hz, needs_declip, setting, applied
    ) if p)


def _process(ctx: StageContext, role: str, params: dict) -> dict:
    input_stage = "trim" if "trim" in ctx.doc["stage_order"] else "sync"
    src = ctx.upstream_dir(input_stage) / f"{role}.flac"
    out = ctx.out_dir / f"{role}.flac"
    setting = nr.resolve_setting(params, role)
    edits = mute_regions(params, ctx.speakers).get(role, [])
    if edits:
        edits = mute_regions(params, ctx.speakers, round(ffmpeg.probe(src)["duration"] * 48000)).get(role, [])
    ctx.progress(f"cleanup 解析: {role}")
    warnings: list[str] = []
    if setting["legacy"]:
        # Preserve the old percentile estimate and gate behavior, including GC regeneration.
        x = ffmpeg.decode_f32(src, rate=8000)
        floor = analysis.find_noise_floor(x, 8000)
        hum = analysis.detect_hum(x, 8000)
        silent = not bool(np.any(x))
        detail = {"recommended_db": None, "confidence": None, "reason": "従来の共通設定を維持しています",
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
    if silent:
        applied = 0.0
        warnings.append("完全無音のためNRと音量増幅を行いません")
    smooth = 0
    if applied > 0 and not setting["legacy"]:
        if "gs" in ffmpeg.afftdn_options():
            smooth = 5
        else:
            warnings.append("このFFmpegはNRの平滑化(gs)に非対応です。FFmpegを更新すると利用できます")
    needs_declip = (
        ctx.doc["stages"]["ingest"]["report"]
        .get("tracks", {}).get(role, {}).get("needs_declip", False)
    )
    before, denoise, after = filter_parts(
        params, floor, hum, needs_declip, setting, applied, smooth, gate_floor
    )
    pad, restore_length = "", ""
    if denoise and not setting["legacy"]:
        # afftdn in FFmpeg 4.4 drops its final 25ms. Feed enough tail to flush it,
        # then retain the exact input sample count; the filter has no start delay.
        samples = round(ffmpeg.probe(src)["duration"] * 48000)
        pad, restore_length = "apad=pad_len=4800,", f",atrim=end_sample={samples}"
    main_nr = f"{pad}{denoise}{restore_length}" if denoise else ""
    chain = ",".join(p for p in (before, main_nr, after) if p)
    tmp = ctx.out_dir / f"_{role}_pregain.flac"
    noise_tmp = ctx.out_dir / f"_{role}_noise.flac"
    noise_preview = f"{role}_noise" if applied > 0 else None
    # Both afftdn instances see exactly the same pre-NR signal and settings.
    if noise_preview:
        graph = (f"[0:a]{before},asplit[main_in][noise_in];"
                 f"[main_in]{main_nr},{after},asplit[keep][meter];"
                 f"[noise_in]{pad}{denoise}:om=n{restore_length}[removed];[meter]ebur128=peak=none[m]")
        extra = ["-map", "[removed]", *ffmpeg.FLAC24, str(noise_tmp)]
    else:
        graph = f"[0:a]{chain},asplit[keep][meter];[meter]ebur128=peak=none[m]"
        extra = []
    ctx.progress(f"cleanup 適用: {role} (NR {applied:g}dB)")
    stderr = ffmpeg.run([
        "-i", str(src), "-filter_complex", graph,
        "-map", "[keep]", *ffmpeg.FLAC24, str(tmp),
        "-map", "[m]", "-f", "null", "-", *extra,
    ])
    summary = stderr[stderr.rfind("Summary:"):]
    match = ffmpeg._EBUR_I.search(summary)
    if not match and not silent:
        raise ffmpeg.FFmpegError(["ebur128", role], stderr)
    measured_i = float(match.group(1)) if match and not silent else None
    gain_db = 0.0 if silent else float(params["target_lufs"]) - measured_i
    ctx.progress(f"cleanup ゲイン整合: {role} ({gain_db:+.1f}dB)")
    # Silence after all filters and gain, so ringing cannot leak into edited samples.
    final_chain = ",".join(p for p in (f"volume={gain_db:.2f}dB", mute_filter(edits)) if p)
    ffmpeg.run(["-i", str(tmp), "-af", final_chain, *ffmpeg.FLAC24, str(out)])
    tmp.unlink()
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
        "nr_mode": setting["mode"], "nr_db": applied, "requested_nr_db": setting["reduction_db"],
        "noise_estimate_db": detail.get("noise_floor_db"),
        "track_noise": setting["track_noise"], "gain_smooth": smooth, "legacy_nr": setting["legacy"],
        "noise_preview": noise_preview, "loudness_before_gain": measured_i,
        "align_gain_db": round(gain_db, 2), "filter_chain": chain, "warnings": warnings,
    }


def run(ctx: StageContext, params: dict) -> dict:
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = dict(zip(ctx.speakers, pool.map(lambda r: _process(ctx, r, params), ctx.speakers)))
    warnings = []
    for role, report in results.items():
        warnings.extend(f"{role}: {warning}" for warning in report["warnings"])
        if report["hum_hz"]:
            warnings.append(f"{role}: {report['hum_hz']}Hz ハムを検出しノッチ適用")
        if abs(report["align_gain_db"]) > 12:
            warnings.append(f"{role}: ラウドネス整合ゲインが {report['align_gain_db']:+.1f}dB と大きい。素材レベルを確認")
    return {"tracks": results, "warnings": warnings}
