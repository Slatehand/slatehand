import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DismissibleDialog } from "../DismissibleDialog";
import { type Scene, type SeamRepairBoundary } from "../api";
import { generationPhaseLabel } from "./generation";
import type { WorkspaceFlatProps } from "./contracts";
import "./seam_repair.css";

export function SceneSeamRepair(props: WorkspaceFlatProps & {
  scene: Scene;
  rightId: string;
  index: number;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const boundary = props.scene.seam_repairs?.find((item) => item.right_segment_id === props.rightId);
  if (!boundary) return null;
  const status = boundary.selected_generation_id ? "已采用" : boundary.outdated ? "需重新修复" : null;
  return (
    <div className="scene-seam-entry">
      <button ref={trigger} type="button" className="text-button" aria-haspopup="dialog" onClick={() => setOpen(true)}>
        修复接缝 · 片段 {props.index} → {props.index + 1}
      </button>
      {status && <span>{status}</span>}
      {open && createPortal(<SeamDialog {...props} boundary={boundary} close={() => {
        setOpen(false);
        trigger.current?.focus();
      }} />, document.body)}
    </div>
  );
}

function SeamDialog({ scene, index, boundary, snapshot, busy, close,
  onGenerateSeamRepair, onChooseSeamRepair, onPreviewSeam }: WorkspaceFlatProps & {
  scene: Scene;
  index: number;
  boundary: SeamRepairBoundary;
  close: () => void;
}) {
  const title = useId();
  const [candidate, setCandidate] = useState<string | null>(null);
  const candidates = boundary.generation_ids.flatMap((id) => {
    const generation = snapshot.generations.find((item) => item.id === id);
    return generation ? [generation] : [];
  });
  const successful = candidates.filter((item) => item.phase === "succeeded");
  const picked = successful.find((item) => item.id === candidate)
    ?? successful.find((item) => item.id === boundary.selected_generation_id)
    ?? successful[0];
  const latest = candidates[0];
  const importPending = latest?.error_code === "artifact_import_failed";
  const showProgress = !importPending && (latest?.phase === "submitting"
    || latest?.phase === "queued" || latest?.phase === "running");
  const original = usePreview(onPreviewSeam, scene.id, boundary, null);
  const repair = usePreview(onPreviewSeam, scene.id, boundary, picked?.id);
  const baseline = boundary.seam_blend ? "短融合" : "硬切";
  const usingBaseline = boundary.selected_generation_id === null;
  const applied = !!picked && picked.id === boundary.selected_generation_id;
  return (
    <div className="seam-dialog-backdrop" onClick={close}>
      <DismissibleDialog onClose={close} aria-modal="true" aria-labelledby={title}
        className="seam-dialog" onClick={(event) => event.stopPropagation()}>
        <header>
          <h2 id={title}>修复接缝 · 片段 {index} → {index + 1}</h2>
          <button type="button" className="secondary-button" onClick={close} autoFocus>关闭</button>
        </header>
        {boundary.insufficient_context ? (
          <p>接缝两侧需要各约 2.6 秒可用视频。</p>
        ) : (
          <SeamComparison original={original.url} repair={repair.url} baseline={baseline} />
        )}
        {original.error && <p role="alert">{original.error}</p>}
        {repair.error && <p role="alert">{repair.error}</p>}
        {successful.length > 1 && (
          <label>修复候选
            <select value={picked?.id ?? ""} onChange={(event) => setCandidate(event.target.value)}>
              {successful.map((item, i) => <option key={item.id} value={item.id}>候选 {successful.length - i}</option>)}
            </select>
          </label>
        )}
        {latest && latest.phase !== "succeeded" && <div className="seam-generation-progress">
          <p role="status">
            {importPending ? "产物待导入" : generationPhaseLabel(latest.phase)}
            {showProgress && latest.phase === "running" && ` ${Math.round(latest.progress * 100)}%`}
            {latest.message && ` · ${latest.message}`}
          </p>
          {showProgress && <progress aria-label="接缝修复进度" max={1}
            value={latest.phase === "submitting" ? undefined : latest.progress} />}
        </div>}
        {boundary.outdated && <p role="status">两侧素材已变更，请重新修复。</p>}
        <footer>
          <button type="button" className="secondary-button" disabled={busy || !boundary.can_generate}
            onClick={() => void onGenerateSeamRepair?.(scene.id, boundary.right_segment_id)}>
            {successful.length ? "再生成一版" : "生成修复"}
          </button>
          <div className="seam-dialog-choice" role="group" aria-label="Scene 成片接法">
            <span>当前使用{usingBaseline ? baseline : " H3 修复"}</span>
            <button type="button" className="secondary-button" aria-pressed={usingBaseline}
              disabled={busy || usingBaseline}
              onClick={() => void onChooseSeamRepair?.(scene.id, boundary.right_segment_id, null)}>
              保留{baseline}
            </button>
            <button type="button" className="secondary-button" aria-pressed={applied}
              disabled={busy || !repair.url || applied}
              onClick={() => picked && void onChooseSeamRepair?.(scene.id, boundary.right_segment_id, picked.id)}>
              采用 H3 修复
            </button>
          </div>
        </footer>
      </DismissibleDialog>
    </div>
  );
}

function usePreview(preview: WorkspaceFlatProps["onPreviewSeam"], sceneId: string, boundary: SeamRepairBoundary,
  generationId: string | null | undefined) {
  const previewRef = useRef(preview);
  useEffect(() => { previewRef.current = preview; }, [preview]);
  const signature = boundary.source_asset_ids.join(":") + String(boundary.seam_blend);
  const key = JSON.stringify([sceneId, boundary.right_segment_id, generationId, signature]);
  const [state, setState] = useState<{ key: string; url: string | null; error: string | null }>({ key, url: null, error: null });
  const { right_segment_id: rightId, insufficient_context: insufficient } = boundary;
  useEffect(() => {
    const controller = new AbortController();
    let url: string | null = null;
    setState({ key, url: null, error: null });
    if (generationId !== undefined && !insufficient && previewRef.current) {
      void previewRef.current(sceneId, rightId, generationId, controller.signal)
        .then((media) => {
          if (controller.signal.aborted) return;
          url = URL.createObjectURL(media);
          setState({ key, url, error: null });
        }).catch((error: unknown) => {
          if (!controller.signal.aborted) setState({ key, url: null, error: error instanceof Error ? error.message : "预览失败。" });
        });
    }
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [key, sceneId, rightId, generationId, insufficient]);
  return state.key === key ? state : { url: null, error: null };
}

function SeamComparison({ original, repair, baseline }: {
  original: string | null;
  repair: string | null;
  baseline: string;
}) {
  const left = useRef<HTMLVideoElement>(null);
  const right = useRef<HTMLVideoElement>(null);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [slow, setSlow] = useState(false);
  function sync() {
    if (!left.current) return;
    const current = left.current.currentTime;
    setTime(current);
    if (right.current && Math.abs(right.current.currentTime - current) > 0.04) right.current.currentTime = current;
  }
  useEffect(() => {
    const source = left.current;
    const target = right.current;
    if (!source || !target || !repair) return;
    target.playbackRate = source.playbackRate;
    target.currentTime = source.currentTime;
    if (!source.paused) void target.play().catch(() => {});
    return () => target.pause();
  }, [repair]);
  function seek(value: number) {
    if (left.current) left.current.currentTime = value;
    if (right.current) right.current.currentTime = value;
    setTime(value);
  }
  function speed() {
    const rate = slow ? 1 : 0.25;
    if (left.current) left.current.playbackRate = rate;
    if (right.current) right.current.playbackRate = rate;
    setSlow(!slow);
  }
  return <>
    <div className="seam-comparison">
      <figure><figcaption>{baseline}</figcaption>
        {original ? <video ref={left} src={original} playsInline
          onLoadedMetadata={(e) => { setDuration(e.currentTarget.duration); e.currentTarget.playbackRate = slow ? 0.25 : 1; }}
          onTimeUpdate={sync} onSeeking={sync}
          onPlay={() => { setPlaying(true); void right.current?.play().catch(() => {}); }}
          onPause={() => { right.current?.pause(); setPlaying(false); }} /> : <p>正在准备预览…</p>}
      </figure>
      <figure><figcaption>H3 修复</figcaption>
        {repair ? <video ref={right} src={repair} playsInline muted /> : <p>选择或生成一个修复候选</p>}
      </figure>
    </div>
    <div className="seam-playback">
      <button type="button" className="secondary-button" disabled={!original} onClick={() => {
        const video = left.current;
        if (!video) return;
        if (video.paused) void video.play().catch(() => {});
        else video.pause();
      }}>{playing ? "暂停" : "播放"}</button>
      <button type="button" className="secondary-button" aria-pressed={slow} onClick={speed}>0.25× 慢放</button>
      <input type="range" aria-label="接缝预览位置" min="0" max={duration} step={1 / 24}
        value={Math.min(time, duration)} disabled={!original} onChange={(event) => seek(Number(event.target.value))} />
    </div>
  </>;
}
