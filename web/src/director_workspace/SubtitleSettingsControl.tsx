import { useRef, useState } from "react";
import { subtitleSettingsApi, type SubtitleStyle } from "../api/subtitles";
import { useEscapeDismiss } from "../DismissibleDialog";

const AUTO_FONT = "sans-serif";
const NUMBERS = [
  { key: "font_size", label: "字号", min: 12, max: 180 },
  { key: "outline_width", label: "描边宽度", min: 0, max: 16 },
  { key: "bottom_margin", label: "底部边距", min: 0, max: 360 },
] as const;

export function SubtitleSettingsControl() {
  const details = useRef<HTMLDetailsElement>(null);
  const [open, setOpen] = useState(false);
  const [style, setStyle] = useState<SubtitleStyle | null>(null);
  const [saved, setSaved] = useState<SubtitleStyle | null>(null);
  const [fonts, setFonts] = useState<string[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEscapeDismiss(details, () => {
    if (details.current) {
      details.current.open = false;
      details.current.querySelector("summary")?.focus();
    }
    setOpen(false);
  }, open);

  const dirty = JSON.stringify(style) !== JSON.stringify(saved);

  async function apply(draft?: SubtitleStyle) {
    setPending(true);
    setError("");
    try {
      const view = await (draft ? subtitleSettingsApi.save(draft) : subtitleSettingsApi.read());
      setFonts(view.fonts);
      setSaved(view.style);
      setStyle(view.style);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setPending(false);
    }
  }

  return (
    <details
      ref={details}
      className="provider-settings subtitle-settings"
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
        if (event.currentTarget.open && style === null && !pending) void apply();
      }}
    >
      <summary aria-label="全局字幕设置">字幕设置</summary>
      <div className="provider-settings-panel">
        {style ? (
          <form onSubmit={(event) => { event.preventDefault(); void apply(style); }}>
            <fieldset disabled={pending}>
              <p className="provider-settings-note">应用于所有项目下一次烧录的 Scene 字幕。</p>
              <label>
                字体
                <select
                  value={style.font_family}
                  onChange={(event) => setStyle({ ...style, font_family: event.target.value })}
                >
                  <option value={AUTO_FONT}>系统默认</option>
                  {style.font_family !== AUTO_FONT && !fonts.includes(style.font_family) ? (
                    <option value={style.font_family} disabled>{style.font_family}（已移除）</option>
                  ) : null}
                  {fonts.map((font) => <option key={font}>{font}</option>)}
                </select>
              </label>
              {NUMBERS.map(({ key, label, min, max }) => (
                <label key={key}>
                  {label}
                  <input
                    type="number"
                    min={min}
                    max={max}
                    value={Number.isNaN(style[key]) ? "" : style[key]}
                    onChange={(event) => setStyle({ ...style, [key]: event.target.valueAsNumber })}
                    required
                  />
                </label>
              ))}
              <p className="provider-settings-note">大小与边距以 1080p 为基准，随画面高度缩放。</p>
              <label>
                文字颜色
                <input type="color" value={style.color} onChange={(event) => setStyle({ ...style, color: event.target.value })} />
              </label>
              <label>
                描边颜色
                <input type="color" value={style.outline_color} onChange={(event) => setStyle({ ...style, outline_color: event.target.value })} />
              </label>
              <div className="scene-subtitle-actions">
                <button className="secondary-button" type="submit" disabled={!dirty}>保存样式</button>
                {saved && fonts.includes(saved.font_family) ? (
                  <a href={subtitleSettingsApi.fontUrl} download>下载已保存字体</a>
                ) : null}
              </div>
            </fieldset>
          </form>
        ) : pending ? <p>正在读取字幕设置…</p> : null}
        {error ? <p role="alert" className="provider-settings-error">{error}</p> : null}
      </div>
    </details>
  );
}
