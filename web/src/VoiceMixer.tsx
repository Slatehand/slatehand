import { useEffect, useRef, useState, type ReactNode } from "react";
import "./voice_mixer.css";

export type VoiceTrack = {
  id: string;
  name: string;
  included?: boolean;
  duration: number;
  url?: string;
  controls: ReactNode;
};

export function VoiceMixer({
  mode = "unison",
  tracks,
  busy,
  values,
  onChange,
  onInclude,
  actions,
  applyLabel,
  onApply,
  children,
}: {
  mode?: "unison" | "timeline";
  tracks: VoiceTrack[];
  busy: boolean;
  values: Record<string, string>;
  onChange: (next: Record<string, string>) => void;
  onInclude?: (id: string, included: boolean) => void;
  actions: ReactNode;
  applyLabel: string;
  onApply?: (starts: Record<string, number>) => void;
  children?: ReactNode;
}) {
  const timeline = mode === "timeline";
  const title = timeline ? "多人配音" : "齐声配音";
  const startLabel = timeline ? "开始时间" : "组内起点";
  const context = useRef<AudioContext | null>(null);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");
  const included = tracks.filter((track) => track.included !== false);
  const starts = Object.fromEntries(
    included.map(({ id }) => [
      id,
      values[id]?.trim() ? Number(values[id]) : NaN,
    ]),
  );
  const valid = Object.values(starts).every(
    (n) => Number.isFinite(n) && n >= 0,
  );
  const ready =
    included.length > 0 &&
    valid &&
    included.every((t) => t.url && t.duration > 0);
  const end =
    included.length && valid
      ? Math.max(...included.map((t) => starts[t.id] + t.duration))
      : 0;
  const sources = JSON.stringify(
    included.map((t) => [t.id, t.url, starts[t.id]]),
  );

  function stop() {
    const current = context.current;
    context.current = null;
    if (current) void current.close();
    setPlaying(false);
  }
  useEffect(() => {
    setPlaying(false);
    return () => {
      if (context.current) void context.current.close();
      context.current = null;
    };
  }, [sources]);

  async function preview() {
    if (playing) return stop();
    setError("");
    if (typeof AudioContext === "undefined") {
      setError("当前浏览器不支持多轨试听。");
      return;
    }
    const audio = new AudioContext();
    context.current = audio;
    setPlaying(true);
    try {
      await audio.resume();
      const buffers = await Promise.all(
        included.map(async (t) => {
          const response = await fetch(t.url!);
          if (!response.ok) throw new Error();
          return audio.decodeAudioData(await response.arrayBuffer());
        }),
      );
      if (context.current !== audio) return;
      const gain = audio.createGain();
      gain.channelCount = 1;
      gain.channelCountMode = "explicit";
      gain.gain.value = 1 / included.length;
      gain.connect(audio.destination);
      // 所有轨道解码完成后共用同一时钟，网络延迟不参与排期。
      const zero = audio.currentTime + 0.05;
      let remaining = included.length;
      buffers.forEach((buffer, i) => {
        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.connect(gain);
        source.onended = () => {
          if (--remaining === 0 && context.current === audio) stop();
        };
        source.start(zero + starts[included[i].id]);
      });
    } catch {
      if (context.current === audio) {
        stop();
        setError("混合试听失败，请检查各轨音频。");
      }
    }
  }
  return (
    <section className="dialogue-mixer" aria-label={title}>
      <div className="mix-actions mix-header">
        <h4>
          {title} · {included.length}
          {onInclude ? " / " + tracks.length : ""} 人
        </h4>
        {actions}
      </div>
      <p>
        {timeline
          ? "开始时间从成品的 0 秒算起。各声部可以依次说话，也可以重叠。调整时间后可直接试听或合成。"
          : "组内起点相对这句对白计算，保留每个人的语速和停顿。"}
      </p>
      {tracks.map((t) => (
        <div className="mix-track" key={t.id}>
          <div className="mix-actions">
            <strong>{t.name}</strong>
            {onInclude && (
              <label className="mix-inclusion">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label={t.name + " 参与合成"}
                  checked={t.included !== false}
                  disabled={busy}
                  onChange={(e) => onInclude(t.id, e.target.checked)}
                />
                参与合成
              </label>
            )}
            <label>
              {startLabel}
              <input
                type="number"
                aria-label={
                  t.name + (timeline ? " " : "") + startLabel + "（秒）"
                }
                min="0"
                step="0.01"
                disabled={busy || t.included === false}
                value={values[t.id] ?? ""}
                onChange={(e) =>
                  onChange({ ...values, [t.id]: e.target.value })
                }
              />{" "}
              秒
            </label>
            <small>
              {t.duration ? t.duration.toFixed(3) + " 秒" : "待选音频"}
            </small>
          </div>
          <div className="mix-lane" aria-hidden="true">
            {t.included !== false && end > 0 && t.duration > 0 && (
              <div
                style={{
                  left: (100 * starts[t.id]) / end + "%",
                  width: (100 * t.duration) / end + "%",
                }}
              />
            )}
          </div>
          {t.controls}
        </div>
      ))}
      <div className="mix-actions mix-footer">
        <button type="button" disabled={!ready} onClick={() => void preview()}>
          {playing ? "停止试听" : "混合试听"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            onChange({
              ...values,
              ...Object.fromEntries(included.map((t) => [t.id, "0"])),
            })
          }
        >
          全部归零
        </button>
        {ready && <span>合计 {end.toFixed(3)} 秒</span>}
        <button
          className="primary-button"
          type="button"
          disabled={busy || !ready || included.length < 2 || !onApply}
          onClick={() => {
            stop();
            onApply?.(starts);
          }}
        >
          {applyLabel}
        </button>
      </div>
      {included.length < 2 && <p>合成 WAV 至少需要两个参与声部。</p>}
      {!valid && <p role="alert">请为每个人填写非负的{startLabel}。</p>}
      {error && <p role="alert">{error}</p>}
      {children}
    </section>
  );
}
