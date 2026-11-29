import { useEffect, useRef, useState } from "react";
import { formatTime } from "../time";

/** A selected interval gets its own zero-based playback timeline. */
export default function SelectionPlayer({ src, start, end }: { src: string; start: number; end: number }) {
  const ref = useRef<HTMLAudioElement>(null);
  const request = useRef(0);
  const [ready, setReady] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [position, setPosition] = useState(0);
  const [error, setError] = useState("");
  const length = Math.max(0, end - start);

  useEffect(() => {
    request.current += 1;
    ref.current?.pause();
    setPlaying(false);
    setPosition(0);
    if (ref.current && ready) ref.current.currentTime = start;
  }, [src, start, end, ready]);

  useEffect(() => setError(""), [src, start, end]);
  useEffect(() => {
    const audio = ref.current;
    return () => { request.current += 1; audio?.pause(); };
  }, []);

  const updatePosition = () => {
    const audio = ref.current;
    if (!audio) return;
    setPosition(Math.max(0, Math.min(length, audio.currentTime - start)));
    if (audio.currentTime >= end || audio.currentTime < start) {
      audio.pause();
      setPlaying(false);
    }
  };
  useEffect(() => {
    if (!playing) return;
    let frame: number;
    const tick = () => { updatePosition(); frame = requestAnimationFrame(tick); };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, start, end]);

  const toggle = async () => {
    const audio = ref.current;
    if (!audio) return;
    if (playing) { request.current += 1; audio.pause(); setPlaying(false); return; }
    setError("");
    const currentRequest = ++request.current;
    try {
      if (audio.currentTime < start || audio.currentTime >= end) audio.currentTime = start;
      await audio.play();
      if (request.current === currentRequest) setPlaying(true);
      else audio.pause();
    } catch {
      if (request.current !== currentRequest) return;
      setPlaying(false);
      setError("音声を再生できませんでした。もう一度試してください。");
    }
  };
  return <div className="selection-player">
    <audio key={src} ref={ref} src={src} preload="metadata" aria-label="選択範囲の音声"
      onLoadStart={() => { request.current += 1; setReady(false); setPlaying(false); }}
      onLoadedMetadata={() => { setReady(true); setError(""); }}
      onTimeUpdate={updatePosition} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}
      onError={() => { request.current += 1; setReady(false); setPlaying(false); setError("試聴音声を読み込めませんでした。上流の成果物を確認してください。"); }} />
    <div className="row">
      <button type="button" onClick={toggle} disabled={!ready || length <= 0}>{playing ? "一時停止" : "再生"}</button>
      <input type="range" aria-label="選択範囲の再生位置" min="0" max={length} step="0.01"
        value={position} disabled={!ready || length <= 0} onChange={e => {
          const next = Number(e.target.value);
          if (ref.current) ref.current.currentTime = start + next;
          setPosition(next);
        }} />
      <output>{formatTime(position)} / {formatTime(length)}</output>
    </div>
    {error && <p className="log" role="alert">{error}</p>}
  </div>;
}
