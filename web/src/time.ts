/** Minutes may exceed 59 for long episodes. Fractional seconds preserve edit precision. */
export function formatTime(seconds: number, precise = false): string {
  const micros = Math.max(0, Math.round((Number.isFinite(seconds) ? seconds : 0) * 1e6));
  const whole = Math.floor(micros / 1e6);
  const fraction = precise ? (micros % 1e6).toString().padStart(6, "0").replace(/0+$/, "") : "";
  return `${Math.floor(whole / 60).toString().padStart(2, "0")}:${(whole % 60).toString().padStart(2, "0")}${fraction ? `.${fraction}` : ""}`;
}

export function parseTime(text: string): number | null {
  const match = text.trim().match(/^(\d+):([0-5]\d)(\.\d{1,6})?$/);
  if (!match) return null;
  const value = Number(match[1]) * 60 + Number(match[2]) + Number(match[3] ?? 0);
  return Number.isFinite(value) ? value : null;
}
