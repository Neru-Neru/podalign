"""Validate manual Cleanup edits and build sample-accurate silence filters."""
from __future__ import annotations

import math

SPEAKERS = ("speaker_a", "speaker_b", "speaker_c")
SR = 48000


def input_length_samples(doc: dict) -> int | None:
    if "trim" in doc["stage_order"]:
        report = doc["stages"]["trim"].get("report", {})
        if "start_sample" in report and "end_sample" in report:
            return report["end_sample"] - report["start_sample"]
    else:
        return doc["stages"]["sync"].get("report", {}).get("program_length_samples")
    return None


def mute_regions(params: dict, speakers=SPEAKERS, length_samples: int | None = None) -> dict[str, list[tuple[int, int]]]:
    value = params.get("mute_regions", {})
    if not isinstance(value, dict) or any(role not in speakers for role in value):
        raise ValueError("mute_regionsには取り込んだ話者ごとの範囲を指定してください")
    result = {}
    for role, ranges in value.items():
        if not isinstance(ranges, list) or len(ranges) > 100:
            raise ValueError(f"{role}: 無音範囲は100件以内の配列で指定してください")
        samples = []
        for region in ranges:
            if not isinstance(region, dict) or set(region) != {"start_s", "end_s"}:
                raise ValueError("無音範囲にはstart_sとend_sを指定してください")
            start, end = region["start_s"], region["end_s"]
            if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                   for v in (start, end)):
                raise ValueError("無音範囲の時刻は有限な数値で指定してください")
            if not 0 <= start < end <= (2 ** 53 / SR):
                raise ValueError("無音範囲は0以上の開始時刻 < 終了時刻で指定してください")
            first, last = math.floor(start * SR + 0.5), math.floor(end * SR + 0.5)
            if first >= last or (length_samples is not None and last > length_samples):
                raise ValueError("無音範囲は音声の長さ以内で、1サンプル以上を選んでください")
            samples.append((first, last))
        merged: list[tuple[int, int]] = []
        for first, last in sorted(samples):
            if merged and first <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(last, merged[-1][1]))
            else:
                merged.append((first, last))
        result[role] = merged
    return result


def mute_filter(regions: list[tuple[int, int]]) -> str:
    if not regions:
        return ""
    condition = "+".join(f"between(n,{first},{last - 1})" for first, last in regions)
    return f"aeval=exprs='if({condition},0,val(0))'"
