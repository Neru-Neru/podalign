import { useEffect, useState } from "react";
import { formatTime, parseTime } from "../time";

export default function TimeInput({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  const [text, setText] = useState(() => formatTime(value, true));
  useEffect(() => setText(formatTime(value, true)), [value]);
  return <input type="text" inputMode="text" placeholder="mm:ss" value={text}
    aria-invalid={parseTime(text) === null} title="mm:ss（小数秒も入力できます）"
    onChange={e => {
      setText(e.target.value);
      const parsed = parseTime(e.target.value);
      if (parsed !== null) onChange(parsed);
    }}
    onBlur={() => setText(formatTime(value, true))} />;
}
