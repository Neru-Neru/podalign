import { useEffect, useRef, useState } from "react";
import Waveform from "./Waveform";

/** Compare the same position in the original, processed, or NR-removed signal. */
export default function ABPlayer({
  label, processedUrl, originalUrl, noiseUrl, peaksUrl,
}: {
  label: string;
  processedUrl: string;
  originalUrl?: string;
  noiseUrl?: string;
  peaksUrl?: string;
}) {
  const audioRef = useRef<HTMLAudioElement>(null);
  const pending = useRef<{ time: number; playing: boolean } | null>(null);
  const [side, setSide] = useState<"A" | "B" | "N">("B");
  const [audioEl, setAudioEl] = useState<HTMLAudioElement | null>(null);
  const [error, setError] = useState("");
  const source = side === "A" && originalUrl ? originalUrl
    : side === "N" && noiseUrl ? noiseUrl : processedUrl;

  useEffect(() => setAudioEl(audioRef.current), []);
  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    setError("");
    audio.load();
  }, [source]);

  const switchTo = (target: "A" | "B" | "N") => {
    const audio = audioRef.current;
    if (!audio || target === side) return;
    // A rapid second switch must retain the first switch's position and play state.
    pending.current = pending.current ?? { time: audio.currentTime, playing: !audio.paused };
    audio.pause();
    setSide(target);
  };
  const ready = () => {
    const audio = audioRef.current;
    const restore = pending.current;
    if (!audio || !restore) return;
    pending.current = null;
    try {
      audio.currentTime = Number.isFinite(audio.duration)
        ? Math.min(restore.time, audio.duration) : restore.time;
      if (restore.playing) void audio.play().catch(() => setError("音声を再生できません。再生ボタンからお試しください。"));
    } catch {
      setError("再生位置を復元できません。再生ボタンからお試しください。");
    }
  };

  return (
    <div style={{ marginBottom: 12 }}>
      <div className="row" style={{ marginBottom: 4 }}>
        <strong style={{ fontSize: 13 }}>{label}</strong>
        {originalUrl && (
          <span>
            <button className={side === "A" ? "" : "ghost"} onClick={() => switchTo("A")}>A: 処理前</button>{" "}
            <button className={side === "B" ? "" : "ghost"} onClick={() => switchTo("B")}>B: 処理後</button>
          </span>
        )}
        {noiseUrl && <button className={side === "N" ? "" : "ghost"} onClick={() => switchTo("N")}>NRが除去した成分</button>}
      </div>
      {side === "N" && <p className="muted">NRが除去した成分です。後段の整音・音量整合は適用していません。</p>}
      {peaksUrl && <Waveform peaksUrl={peaksUrl} audio={audioEl} />}
      <audio ref={audioRef} controls preload="none" src={source} onLoadedMetadata={ready}
        onError={() => { pending.current = null; setError("音声を読み込めません。再実行してからお試しください。"); }}
        style={{ width: "100%", height: 32, marginTop: 4 }} />
      {error && <p role="alert" className="log">{error}</p>}
    </div>
  );
}
