import { useEffect, useRef, useState } from "react";

// 标签页内只保存编辑状态。媒体、运行状态和可执行动作仍从 Core 快照读取。
export function usePlaygroundState<T>(
  name: string,
  initial: T | (() => T),
  valid: (value: unknown) => boolean,
  restore?: (value: unknown) => unknown,
) {
  const key = "slatehand.playground.v1." + name;
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = sessionStorage.getItem(key);
      if (raw !== null) {
        const parsed: unknown = JSON.parse(raw);
        const saved = restore ? restore(parsed) : parsed;
        if (valid(saved)) return saved as T;
      }
    } catch {
      // 浏览器禁用存储或草稿损坏时仍可编辑。
    }
    return typeof initial === "function" ? (initial as () => T)() : initial;
  });
  const saved = useRef(value);
  const [saveFailed, setSaveFailed] = useState(false);
  useEffect(() => {
    if (saved.current === value) return;
    try {
      sessionStorage.setItem(key, JSON.stringify(value));
      saved.current = value;
      setSaveFailed(false);
    } catch {
      setSaveFailed(true);
    }
  }, [key, value]);
  return [value, setValue, saveFailed] as const;
}
