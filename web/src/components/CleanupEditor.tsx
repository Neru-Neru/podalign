import { useEffect, useState } from "react";
import { api, Project, ROLE_LABELS, speakerRoles } from "../api";
import { formatTime } from "../time";
import SelectionPlayer from "./SelectionPlayer";
import TimeInput from "./TimeInput";
import MuteWaveform, { AudioRegion, WavePeaks } from "./MuteWaveform";

export default function CleanupEditor({ project, params, onChange, revision }: {
  project: Project; params: Record<string, any>; revision: string;
  onChange: (path: string[], value: unknown) => void;
}) {
  const speakers = speakerRoles(project);
  const [role, setRole] = useState(speakers[0] ?? "speaker_a");
  const speakerKey = speakers.join(",");
  useEffect(() => {
    if (!speakerKey.split(",").includes(role)) setRole(speakerKey.split(",")[0] || "speaker_a");
  }, [speakerKey, role]);
  const [data, setData] = useState<WavePeaks | null>(null);
  const [loadError, setLoadError] = useState("");
  const [selection, setSelection] = useState({ start: 0, end: 0 });
  const inputStage = project.stage_order.includes("trim") ? "trim" : "sync";
  const duration = Number(inputStage === "trim" ? project.stages.trim?.report?.output_length_s ?? 0
    : Number(project.stages.sync?.report?.program_length_samples ?? 0) / 48000) || data?.duration || 0;
  const regions: AudioRegion[] = params.mute_regions?.[role] ?? [];
  const selected = selection.end > selection.start;

  useEffect(() => {
    let alive = true;
    setData(null);
    setLoadError("");
    setSelection({ start: 0, end: 0 });
    fetch(api.peaksUrl(project.id, inputStage, role, revision)).then(r => {
      if (!r.ok) throw Error("peaks unavailable");
      return r.json();
    }).then(d => { if (alive) setData(d); }).catch(() => {
      if (alive) setLoadError("波形を読み込めません。上流ステージを実行してください。");
    });
    return () => { alive = false; };
  }, [project.id, inputStage, role, revision]);

  const save = (next: AudioRegion[]) => onChange(["mute_regions"], { ...params.mute_regions, [role]: next });
  const mute = () => {
    if (!selected) return;
    const sorted = [...regions, { start_s: selection.start, end_s: selection.end }].sort((a, b) => a.start_s - b.start_s);
    const merged: AudioRegion[] = [];
    for (const r of sorted) {
      const last = merged[merged.length - 1];
      if (last && r.start_s <= last.end_s) last.end_s = Math.max(last.end_s, r.end_s);
      else merged.push({ ...r });
    }
    save(merged);
  };
  const clamp = (value: number) => Math.max(0, Math.min(duration, Math.round(value * 48000) / 48000));

  return <section className="cleanup-editor">
    <h4>範囲を選んで無音化</h4>
    <p className="muted">波形をドラッグして右クリック →「無音にする」。オレンジ色が無音化する範囲です。設定後にCleanupを実行すると反映されます。</p>
    <label>編集する音声{" "}
      <select aria-label="無音化する話者" value={role} onChange={e => setRole(e.target.value)}>
        {speakers.map(r => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
      </select>
    </label>
    <p className="muted">長い音声は大まかに選択して「選択範囲を拡大」。拡大後は表示位置を移動し、選択範囲の左右のハンドルで細かく調整できます。</p>
    <MuteWaveform projectId={project.id} stage={inputStage} role={role} revision={revision}
      data={data} duration={duration} regions={regions} selection={selection}
      onSelect={setSelection} onMute={mute} />
    <div className="trim-fields">
      <label>無音開始 (mm:ss)<TimeInput value={selection.start}
        onChange={v => { const start = clamp(v); setSelection(s => ({ start, end: Math.max(start, s.end) })); }} /></label>
      <label>無音終了 (mm:ss)<TimeInput value={selection.end}
        onChange={v => { const end = clamp(v); setSelection(s => ({ start: Math.min(s.start, end), end })); }} /></label>
      <button type="button" disabled={!selected} onClick={mute}>無音にする</button>
    </div>
    {loadError && <p className="muted">{loadError}</p>}
    {selected && <SelectionPlayer key={role + revision}
      src={api.previewUrl(project.id, inputStage, role, revision)} start={selection.start} end={selection.end} />}
    <p className="muted">試聴は整音前の音声です。無音化の結果は実行後の「B: 処理後」で確認できます。</p>
    {regions.length > 0 && <ul className="mute-list">
      {regions.map((r, i) => <li key={i}>
        <button type="button" className="ghost small"
          aria-label={`無音範囲${i + 1}を選択`}
          onClick={() => setSelection({ start: r.start_s, end: r.end_s })}>
          {formatTime(r.start_s, true)} – {formatTime(r.end_s, true)}
        </button>{" "}
        <button type="button" className="ghost small" aria-label={`無音範囲${i + 1}を削除`}
          onClick={() => save(regions.filter((_, index) => index !== i))}>削除</button>
      </li>)}
    </ul>}
  </section>;
}
