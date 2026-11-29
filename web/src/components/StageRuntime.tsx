import { useEffect, useState } from "react";
import { StageState } from "../api";
import { formatTime } from "../time";

export default function StageRuntime({ state }: { state: StageState }) {
  const [now, setNow] = useState(Date.now());
  const running = state.status === "running";
  useEffect(() => {
    setNow(Date.now());
    if (!running) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [running, state.started_at]);
  if (!state.started_at) return null;
  const finish = running ? now : Date.parse(state.finished_at ?? "");
  const elapsed = (finish - Date.parse(state.started_at)) / 1000;
  if (!Number.isFinite(elapsed)) return null;
  return <span className="stage-runtime">{running ? "経過" : "処理時間"} {formatTime(elapsed)}</span>;
}
