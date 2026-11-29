import { ROLE_LABELS } from "../api";

export interface NRSetting {
  mode: "auto" | "manual" | "off";
  reduction_db: number;
  track_noise: boolean;
}

export function speakerNR(params: Record<string, any>, role: string): NRSetting {
  return params.nr_by_speaker?.[role] ?? params.nr_default ?? {
    mode: "manual", reduction_db: Math.min(Number(params.nr_max_db ?? 12), 12), track_noise: true,
  };
}

export default function CleanupFields({ params, speakers, onChange }: {
  params: Record<string, any>;
  speakers: string[];
  onChange: (path: string[], value: unknown) => void;
}) {
  return <div className="cleanup-fields">
    <label className="row">
      <input type="checkbox" checked={Boolean(params.declick_enabled)}
        onChange={e => onChange(["declick_enabled"], e.target.checked)} />
      カサカサ音・細かなクリックを抑える
    </label>
    <p className="muted">短い擦れ音やクリックを抑えます。長く続く擦れ音が残る場合は、話者別のノイズ除去を調整するか、下の波形でその範囲を無音にできます。実行後は声への影響も試聴してください。</p>
    <p className="muted">自動は0・3・6dBから控えめに選びます。無効にするとノイズ除去だけを外します。</p>
    {speakers.map(role => {
      const setting = speakerNR(params, role);
      const advanced = role in (params.track_denoise_mode ?? {}) || (params.denoise_mode ?? "legacy") !== "legacy";
      const legacy = !params.nr_by_speaker?.[role] && !params.nr_default;
      const change = (patch: Partial<NRSetting>) => onChange(["nr_by_speaker"], {
        ...params.nr_by_speaker, [role]: { ...setting, ...patch },
      });
      return <fieldset key={role} className="cleanup-speaker" disabled={advanced}>
        <legend>{ROLE_LABELS[role] ?? role}</legend>
        {advanced && <p className="muted">下の詳細モード指定を使用中です。「話者別設定／従来設定」に戻すと、この設定を使います。</p>}
        <div className="params">
          <label>ノイズ除去
            <select value={setting.mode} onChange={e => change({ mode: e.target.value as NRSetting["mode"] })}>
              <option value="auto">自動</option>
              <option value="manual">手動</option>
              <option value="off">無効</option>
            </select>
          </label>
          <label>手動の除去量 (dB)
            <input type="number" min="0" max="12" step="0.1" value={setting.reduction_db}
              disabled={setting.mode !== "manual"}
              onChange={e => change({ reduction_db: Number(e.target.value) })} />
          </label>
        </div>
        {legacy && <p className="muted">従来の共通設定を維持しています。この話者を変更すると話者別設定になります。</p>}
        <details>
          <summary>詳細設定</summary>
          <label className="row">ノイズ量の自動追従
            <input type="checkbox" checked={setting.track_noise} disabled={setting.mode === "off"}
              onChange={e => change({ track_noise: e.target.checked })} />
          </label>
          <p className="muted">自動判定とは別の設定です。有効にすると加工中にノイズの推定値を追従させます。</p>
        </details>
      </fieldset>;
    })}
  </div>;
}
