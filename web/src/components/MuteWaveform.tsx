import { useEffect, useRef, useState } from "react";
import type { PointerEvent as ReactPointerEvent } from "react";
import { api } from "../api";
import { formatTime } from "../time";
import TimeInput from "./TimeInput";

export interface AudioRegion { start_s: number; end_s: number; }
export interface WavePeaks { peaks: number[]; duration: number; start_s?: number; end_s?: number; }
interface Selection { start: number; end: number; }
const MIN_SPAN = 1;
const DETAIL_SPAN = 120;
const snap = (value: number) => Math.round(value * 48000) / 48000;

/** Keep viewport coordinates separate from the absolute audio edit timeline. */
export default function MuteWaveform({ projectId, stage, role, revision, data, duration, regions, selection, onSelect, onMute }: {
  projectId: string; stage: string; role: string; revision: string;
  data: WavePeaks | null; duration: number; regions: AudioRegion[]; selection: Selection;
  onSelect: (next: Selection) => void; onMute: () => void;
}) {
  const [view, setView] = useState<{ start: number; end: number | null }>({ start: 0, end: null });
  const [detail, setDetail] = useState<{ url: string; data: WavePeaks } | null>(null);
  const [detailStatus, setDetailStatus] = useState("");
  const [menu, setMenu] = useState<{ x: number; y: number } | null>(null);
  const [width, setWidth] = useState(0);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ mode: "new" | "start" | "end"; anchor: number } | null>(null);
  const viewEnd = Math.min(duration, view.end ?? duration);
  const viewStart = Math.max(0, Math.min(view.start, viewEnd));
  const span = Math.max(0, viewEnd - viewStart);
  const selected = selection.end > selection.start;
  const zoomed = span < duration;
  const detailUrl = zoomed && span > 0 && span <= DETAIL_SPAN
    ? api.peaksRangeUrl(projectId, stage, role, viewStart, viewEnd, revision) : "";
  const waveform = detail?.url === detailUrl ? detail.data : data;

  useEffect(() => {
    setView({ start: 0, end: null });
    setDetail(null);
    setMenu(null);
    drag.current = null;
  }, [projectId, stage, role, revision]);
  useEffect(() => {
    if (!detailUrl) { setDetailStatus(""); return; }
    let alive = true;
    const controller = new AbortController();
    setDetailStatus("詳細波形を読み込み中…");
    const timer = window.setTimeout(() => {
      fetch(detailUrl, { signal: controller.signal }).then(r => {
        if (!r.ok) throw Error("peaks unavailable");
        return r.json() as Promise<WavePeaks>;
      }).then(next => {
        if (!alive) return;
        setDetail({ url: detailUrl, data: next });
        setDetailStatus("");
      }).catch(() => {
        if (alive) setDetailStatus("詳細波形を読み込めません。全体波形を拡大して表示しています。");
      });
    }, 150);
    return () => { alive = false; controller.abort(); clearTimeout(timer); };
  }, [detailUrl]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const observer = new ResizeObserver(() => setWidth(canvas.clientWidth));
    observer.observe(canvas);
    setWidth(canvas.clientWidth);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    if (!menu) return;
    const close = () => setMenu(null);
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") close(); };
    window.addEventListener("pointerdown", close);
    window.addEventListener("keydown", key);
    return () => { window.removeEventListener("pointerdown", close); window.removeEventListener("keydown", key); };
  }, [menu]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !width) return;
    const dpr = devicePixelRatio || 1;
    canvas.width = width * dpr; canvas.height = 120 * dpr;
    const g = canvas.getContext("2d")!;
    g.scale(dpr, dpr);
    const x = (time: number) => span ? (time - viewStart) / span * width : 0;
    const fillRange = (start: number, end: number) => {
      const first = Math.max(viewStart, start), last = Math.min(viewEnd, end);
      if (last > first) g.fillRect(x(first), 0, x(last) - x(first), 120);
    };
    g.fillStyle = "#24282f"; g.fillRect(0, 0, width, 120);
    g.fillStyle = "#758091";
    if (waveform?.peaks.length && span) {
      const first = waveform.start_s ?? 0;
      const length = (waveform.end_s ?? waveform.duration) - first;
      const bin = length / waveform.peaks.length;
      // Aggregate by screen pixel, retaining peaks without drawing overlapping coarse bins.
      for (let px = 0; px < width; px++) {
        const from = Math.max(0, Math.floor((viewStart + px / width * span - first) / bin));
        const to = Math.min(waveform.peaks.length, Math.ceil((viewStart + (px + 1) / width * span - first) / bin));
        let peak = 0;
        for (let i = from; i < to; i++) peak = Math.max(peak, waveform.peaks[i]);
        const height = Math.max(1, peak * 54);
        g.fillRect(px, 60 - height, 1, height * 2);
      }
    }
    g.fillStyle = "rgba(224,166,60,.35)";
    regions.forEach(r => fillRange(r.start_s, r.end_s));
    g.fillStyle = "rgba(79,142,247,.3)";
    fillRange(selection.start, selection.end);
    if (selected) {
      g.strokeStyle = "#79afff"; g.lineWidth = 2;
      [selection.start, selection.end].forEach(time => {
        if (time < viewStart || time > viewEnd) return;
        const px = Math.max(1, Math.min(width - 1, x(time)));
        g.beginPath(); g.moveTo(px, 0); g.lineTo(px, 120); g.stroke();
        g.fillStyle = "#79afff"; g.fillRect(Math.max(0, Math.min(width - 8, px - 4)), 44, 8, 32);
      });
    }
  }, [width, waveform, viewStart, viewEnd, span, selection, regions, selected]);

  const changeView = (start: number, length: number) => {
    const nextSpan = Math.min(duration, Math.max(Math.min(MIN_SPAN, duration), length));
    const nextStart = Math.max(0, Math.min(duration - nextSpan, start));
    drag.current = null;
    setMenu(null);
    setView({ start: nextStart, end: nextStart + nextSpan });
  };
  const zoom = (factor: number) => {
    const visibleSelection = selected && selection.end >= viewStart && selection.start <= viewEnd;
    const center = visibleSelection ? (Math.max(viewStart, selection.start) + Math.min(viewEnd, selection.end)) / 2
      : (viewStart + viewEnd) / 2;
    const length = Math.min(duration, Math.max(Math.min(MIN_SPAN, duration), span * factor));
    changeView(center - length / 2, length);
  };
  const focusSelection = () => {
    const length = Math.max(Math.min(MIN_SPAN, duration), (selection.end - selection.start) * 1.5);
    changeView((selection.start + selection.end - length) / 2, length);
  };
  const timeAt = (clientX: number) => {
    const rect = canvasRef.current!.getBoundingClientRect();
    return Math.max(0, Math.min(duration, snap(viewStart + Math.max(0, Math.min(1, (clientX - rect.left) / rect.width)) * span)));
  };
  const move = (e: ReactPointerEvent<HTMLCanvasElement>) => {
    const current = drag.current;
    if (!current) return;
    const time = timeAt(e.clientX);
    if (current.mode === "start") onSelect({ start: Math.min(time, selection.end), end: selection.end });
    else if (current.mode === "end") onSelect({ start: selection.start, end: Math.max(time, selection.start) });
    else onSelect({ start: Math.min(current.anchor, time), end: Math.max(current.anchor, time) });
  };

  return <div className="mute-waveform">
    <div className="row mute-zoom-controls">
      <button type="button" className="ghost small" onClick={() => zoom(0.5)}
        disabled={span <= Math.min(MIN_SPAN, duration)}>拡大</button>
      <button type="button" className="ghost small" onClick={() => zoom(2)} disabled={!zoomed}>縮小</button>
      <button type="button" className="ghost small" disabled={!selected} onClick={focusSelection}>選択範囲を拡大</button>
      <button type="button" className="ghost small" disabled={!zoomed} onClick={() => changeView(0, duration)}>全体表示</button>
      <output className="muted" aria-label="波形の表示範囲">
        {formatTime(viewStart, true)} – {formatTime(viewEnd, true)}（{formatTime(span, true)}）
      </output>
    </div>
    <div className="mute-wave-wrap">
      <canvas ref={canvasRef} className="mute-wave" aria-label="無音範囲選択波形"
        onPointerDown={e => {
          if (e.button !== 0 || !span) return;
          setMenu(null);
          const time = timeAt(e.clientX);
          const tolerance = span / Math.max(width, 1) * 10;
          const left = selection.start >= viewStart && selection.start <= viewEnd ? Math.abs(time - selection.start) : Infinity;
          const right = selection.end >= viewStart && selection.end <= viewEnd ? Math.abs(time - selection.end) : Infinity;
          const mode = selected && Math.min(left, right) <= tolerance
            ? left <= right ? "start" : "end" : "new";
          drag.current = { mode, anchor: time };
          if (mode === "new") onSelect({ start: time, end: time });
          e.currentTarget.setPointerCapture(e.pointerId);
        }} onPointerMove={move} onPointerUp={e => { move(e); drag.current = null; }}
        onPointerCancel={() => { drag.current = null; }}
        onContextMenu={e => {
          e.preventDefault();
          if (!selected) return;
          const rect = e.currentTarget.getBoundingClientRect();
          setMenu({ x: Math.max(0, Math.min(rect.width - 130, e.clientX - rect.left)), y: e.clientY - rect.top });
        }} />
      {menu && <div className="context-menu" role="menu" style={{ left: menu.x, top: menu.y }}
        onPointerDown={e => e.stopPropagation()}>
        <button role="menuitem" type="button" onClick={() => { onMute(); setMenu(null); }}>無音にする</button>
      </div>}
    </div>
    <div className="mute-ruler" aria-hidden="true">
      {[0, 0.25, 0.5, 0.75, 1].map(f => <span key={f}>{formatTime(viewStart + span * f, span < 10)}</span>)}
    </div>
    {zoomed && <div className="mute-navigation">
      <div className="row">
        <button type="button" className="ghost small" aria-label="表示範囲を前へ"
          disabled={viewStart <= 0} onClick={() => changeView(viewStart - span * 0.8, span)}>← 前へ</button>
        <input type="range" aria-label="波形の表示位置" min="0" max={Math.max(0, duration - span)}
          step={1 / 48000} value={viewStart} onChange={e => changeView(Number(e.target.value), span)} />
        <button type="button" className="ghost small" aria-label="表示範囲を後へ"
          disabled={viewEnd >= duration} onClick={() => changeView(viewStart + span * 0.8, span)}>次へ →</button>
      </div>
      <label className="muted">表示開始 (mm:ss) <TimeInput value={viewStart} onChange={v => changeView(v, span)} /></label>
    </div>}
    {detailStatus && <p className="muted" role="status">{detailStatus}</p>}
  </div>;
}
