"""Bundled Silero VAD, using NumPy and ONNX Runtime only (no torch or downloads)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np

MODEL_DIR = Path(__file__).resolve().parent.parent / "models"
MODEL_VERSION = "silero-vad-v6.2.3"


class VADError(RuntimeError):
    pass


class SileroVAD:
    """One instance per track: recurrent state must never be shared by speakers."""

    frame_samples = 256

    def __init__(self):
        try:
            import onnxruntime as ort

            ort.disable_telemetry_events()

            manifest = json.loads((MODEL_DIR / "silero_vad.json").read_text(encoding="utf-8"))
            model = MODEL_DIR / "silero_vad.onnx"
            if manifest["version"] != MODEL_VERSION:
                raise ValueError("モデルの版が一致しません")
            if hashlib.sha256(model.read_bytes()).hexdigest() != manifest["sha256"]:
                raise ValueError("モデルのSHA-256が一致しません")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(
                str(model), sess_options=options, providers=["CPUExecutionProvider"]
            )
            self.state = np.zeros((2, 1, 128), dtype=np.float32)
            self.context = np.zeros((1, 32), dtype=np.float32)
        except Exception as exc:
            raise VADError(f"発話検出モデルを読み込めません: {exc}") from exc

    def __call__(self, frame: np.ndarray) -> float:
        if frame.shape != (self.frame_samples,):
            raise ValueError("VAD入力は8kHz・256サンプルで指定してください")
        try:
            samples = frame.astype(np.float32, copy=False).reshape(1, -1)
            inputs = np.concatenate((self.context, samples), axis=1)
            probability, self.state = self.session.run(
                None, {"input": inputs, "state": self.state, "sr": np.array(8000, dtype=np.int64)}
            )
            self.context = inputs[:, -32:].copy()
            value = float(np.asarray(probability).reshape(-1)[0])
            if not np.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("発話確率が不正です")
            return value
        except Exception as exc:
            raise VADError(f"発話検出に失敗しました: {exc}") from exc
