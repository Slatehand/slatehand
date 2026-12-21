import { useEffect, useRef, useState } from "react";
import { AudioPlayer } from "../AudioPlayer";
import { DismissibleDialog } from "../DismissibleDialog";
import type { AudioTrimSettings, ProjectAsset } from "../api";

export function AudioTrimDialog({ asset, duration, busy, onTrim, onClose }: {
  asset: ProjectAsset;
  duration: number;
  busy: boolean;
  onTrim: (assetId: string, settings: AudioTrimSettings) => Promise<boolean>;
  onClose: () => void;
}) {
  const player = useRef<HTMLAudioElement>(null);
  const [startText, setStart] = useState("0");
  // 保留 Core 按采样帧计算的原始时长，舍入可能让终点越界。
  const [endText, setEnd] = useState(String(duration));
  const [name, setName] = useState("");
  const [previewing, setPreviewing] = useState(false);
  const [playError, setPlayError] = useState(false);
  const start = Number(startText);
  const end = Number(endText);
  const inRange = startText !== "" && endText !== "" && start >= 0 && start < end && end <= duration;
  const valid = inRange && (start > 0 || end < duration);
  const disabled = busy || !asset.allowed_actions.includes("audio_trim");

  useEffect(() => {
    const audio = player.current;
    if (!audio || !previewing) return;
    // timeupdate 间隔可能比选段还长，前台逐帧检查试听终点。
    let frame: number;
    const checkEnd = () => {
      cancelAnimationFrame(frame);
      if (audio.currentTime >= end || audio.currentTime + 0.001 < start) {
        audio.pause();
        setPreviewing(false);
      } else {
        frame = requestAnimationFrame(checkEnd);
      }
    };
    frame = requestAnimationFrame(checkEnd);
    audio.addEventListener("timeupdate", checkEnd);
    return () => {
      cancelAnimationFrame(frame);
      audio.removeEventListener("timeupdate", checkEnd);
    };
  }, [previewing, start, end]);

  function stopPreview() {
    if (previewing) player.current?.pause();
    setPreviewing(false);
  }

  function preview() {
    const audio = player.current;
    if (!audio) return;
    if (previewing) return stopPreview();
    audio.currentTime = start;
    setPlayError(false);
    setPreviewing(true);
    void audio.play().catch((error: DOMException) => {
      if (error.name !== "AbortError") {
        setPreviewing(false);
        setPlayError(true);
      }
    });
  }

  function boundary(label: string, value: string, update: (value: string) => void) {
    return <div className="audio-trim-boundary">
      <label>
        <span>{label}（秒）</span>
        <input aria-label={`截取${label}时间`} type="number" min="0" max={duration}
          step="any" required value={value} disabled={disabled}
          onChange={(event) => { stopPreview(); update(event.target.value); }} />
      </label>
      <button className="secondary-button" type="button" disabled={disabled} onClick={() => {
        const audio = player.current;
        if (!audio) return;
        const position = audio.ended || audio.currentTime >= audio.duration
          ? duration : Math.min(duration, Number(audio.currentTime.toFixed(3)));
        stopPreview();
        update(String(position));
      }}>用当前位置作为{label}</button>
    </div>;
  }

  return <div className="audio-effect-dialog-backdrop" role="presentation">
    <DismissibleDialog onClose={onClose} className="audio-effect-dialog audio-trim-dialog"
      aria-modal="true" aria-label="截取音频">
      <header>
        <div>
          <p className="eyebrow">Audio trim</p>
          <h3>截取音频</h3>
          <p>源文件：{asset.display_name ?? asset.id}</p>
        </div>
        <button className="dialog-close-button" type="button" aria-label="关闭音频截取"
          disabled={busy} onClick={onClose}>×</button>
      </header>
      <form onSubmit={async (event) => {
        event.preventDefault();
        if (!valid || disabled) return;
        stopPreview();
        if (await onTrim(asset.id, {
          start_seconds: start, end_seconds: end, ...(name.trim() ? {name: name.trim()} : {}),
        })) onClose();
      }}>
        <AudioPlayer ref={player} preload="metadata" src={asset.content_url} label="原音频"
          onPause={() => setPreviewing(false)} onEnded={() => setPreviewing(false)} />
        <fieldset className="audio-effect-time-range">
          <legend>保留时间范围</legend>
          <div>
            {boundary("开始", startText, setStart)}
            {boundary("结束", endText, setEnd)}
          </div>
          <span className="audio-trim-track" aria-hidden="true">
            {inRange && <span style={{left: `${start / duration * 100}%`, right: `${(1 - end / duration) * 100}%`}} />}
          </span>
          {!inRange ? <small role="alert">结束时间须晚于开始时间，两者均需在原音频时长内。</small>
            : <small role="status">{valid
              ? `选段时长 ${Number((end - start).toFixed(6))} 秒。将另存为 WAV，原音频保留。`
              : "拖动播放进度条标记起止点，或直接输入时间。请至少裁掉一端。"}</small>}
          {playError && <small role="alert">无法试听，请检查原音频是否可播放。</small>}
          <div>
            <button type="button" className="secondary-button" disabled={!valid || busy}
              onClick={preview}>{previewing ? "停止试听" : "试听选段"}</button>
            <button type="button" className="secondary-button" disabled={disabled}
              onClick={() => { stopPreview(); setStart("0"); setEnd(String(duration)); }}>重置范围</button>
          </div>
        </fieldset>
        <label>
          <span>副本名称（可选）</span>
          <input type="text" maxLength={120} value={name} disabled={disabled}
            placeholder="留空则使用原名和截取时间" onChange={(event) => setName(event.target.value)} />
        </label>
        <small>相同内容会复用已有音频并保留其名称。</small>
        <footer>
          <button className="secondary-button" type="button" disabled={busy} onClick={onClose}>取消</button>
          <button className="primary-button" type="submit" disabled={disabled || !valid}>创建截取副本</button>
        </footer>
      </form>
    </DismissibleDialog>
  </div>;
}
