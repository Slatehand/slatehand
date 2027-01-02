import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DismissibleDialog } from "./DismissibleDialog";
import { request } from "./api";
import "./project-footage.css";

type Action = "status" | "open" | "refresh" | "initialize" | "start" | "retry";

interface Chapter {
  title: string;
  range_us: [number, number];
}

interface Source {
  name: string;
  bytes: number;
  duration_us?: number;
  width?: number;
  height?: number;
  frame_rate?: string | null;
  codec?: string | null;
  audio_tracks?: { index: number; codec?: string; language?: string }[];
  subtitle_tracks?: number;
  chapters?: Chapter[];
  issue?: string;
}

interface Job {
  state: "queued" | "running" | "done" | "failed" | "paused" | "cancelled";
  progress: {
    files?: number;
    finished_files?: number;
    total_us?: number;
    indexed_us?: number;
    reused_us?: number;
    failed_files?: number;
    failed_chunks?: number;
    issues?: string[];
    current_source?: string;
    phase?: "probing" | "fingerprinting" | "analyzing";
  };
  error?: { message: string };
}

interface Panel {
  state: "unavailable" | "uninitialized" | "preparing" | "ready";
  message?: string | null;
  can_open_directory: boolean;
  files?: Source[];
  truncated?: boolean;
  job?: Job | null;
  capabilities?: { ocr: string | null; asr: boolean; vision: boolean };
}

const STATES = {
  queued: "排队中",
  running: "分析中",
  done: "分析完成",
  failed: "分析中断",
  paused: "已暂停",
  cancelled: "已取消",
};

function clock(microseconds: number) {
  const seconds = Math.floor(microseconds / 1_000_000);
  return [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
    .map((value) => String(value).padStart(2, "0")).join(":");
}

function frameRate(rate?: string | null) {
  const [numerator, denominator] = (rate ?? "").split("/").map(Number);
  return denominator && Number.isFinite(numerator) ? (numerator / denominator).toFixed(2) : "未知";
}

function fileIssue(code: string) {
  if (code === "ffprobe_unavailable") return "本机缺少 ffprobe";
  if (code === "source_changed") return "文件正在写入，请完成复制后刷新";
  if (code === "footage_inventory_partial") return "读取超时，后台分析可继续处理";
  return "读取失败，请检查原片是否完整";
}

export function ProjectFootage({ projectId, onClose }: { projectId: string; onClose: () => void }) {
  const [panel, setPanel] = useState<Panel>();
  const [files, setFiles] = useState<Source[]>();
  const [truncated, setTruncated] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const current = useRef<AbortController | null>(null);
  const path = `/api/projects/${projectId}/structured-director/footage/project_panel`;

  function send(action: Action) {
    if (current.current) return;
    const controller = new AbortController();
    current.current = controller;
    if (action !== "status") setBusy(true);
    setError("");
    void request<Panel>(path, (value) => {
      if (!value || typeof value !== "object" || !(action === "open" ? "opened" in value : "state" in value)) {
        throw new Error("服务端返回了无法识别的实录素材状态。");
      }
      return value as Panel;
    }, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action }),
      signal: controller.signal,
    }).then((data) => {
      if (controller.signal.aborted || action === "open") return;
      setPanel(data);
      if (data.files) {
        setFiles(data.files);
        setTruncated(Boolean(data.truncated));
      }
    }).catch((reason: unknown) => {
      if (!controller.signal.aborted) {
        setError(reason instanceof Error ? reason.message : "暂时无法读取实录素材。");
      }
    }).finally(() => {
      if (current.current === controller) {
        current.current = null;
        setBusy(false);
      }
    });
  }

  useEffect(() => {
    send("refresh");
    return () => {
      current.current?.abort();
      current.current = null;
    };
    // The panel is remounted for a different project.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);

  const job = panel?.job;
  const active = job?.state === "queued" || job?.state === "running";
  useEffect(() => {
    if (!active && panel?.state !== "preparing") return;
    const timer = window.setInterval(() => send("status"), 1500);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [active, panel?.state, path]);

  const progress = job?.progress;
  const analyzed = (progress?.indexed_us ?? 0) + (progress?.reused_us ?? 0);
  const phase = progress?.phase === "probing" ? "正在读取" :
    progress?.phase === "fingerprinting" ? "正在核对原片" : "正在分析";
  const retry = job?.state === "failed" || job?.state === "paused" || Boolean(
    progress?.failed_files || progress?.failed_chunks || progress?.issues?.length,
  );

  return createPortal(
    <div className="project-footage-backdrop">
    <DismissibleDialog className="project-footage" onClose={onClose} aria-label="实录素材" aria-modal="true">
      <header className="project-footage-header">
        <h2>实录素材</h2>
        <button type="button" className="secondary-button" onClick={onClose}>关闭</button>
      </header>
      <p>把录像拖到当前项目的 <code>footage</code> 文件夹，然后刷新并开始分析。项目 Agent 可检索和审片，并将静音裁片用于影片。</p>
      <div className="project-footage-actions">
        {panel?.can_open_directory && (
          <button type="button" className="secondary-button" disabled={busy} onClick={() => send("open")}>
            打开原片文件夹
          </button>
        )}
        <button type="button" className="secondary-button" disabled={busy} onClick={() => send("refresh")}>
          刷新原片
        </button>
        {panel?.state === "uninitialized" && (
          <button type="button" className="primary-button" disabled={busy || !files?.length} onClick={() => send("initialize")}>
            初始化并开始分析
          </button>
        )}
        {panel?.state === "ready" && (
          <>
            <button type="button" className="primary-button" disabled={busy || active || !files?.length} onClick={() => send("start")}>
              开始分析
            </button>
            {retry && (
              <button type="button" className="secondary-button" disabled={busy || active || !files?.length} onClick={() => send("retry")}>
                继续或重试分析
              </button>
            )}
          </>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {panel?.message && <p role="status">{panel.message}</p>}
      {!panel && !error && <p role="status">正在读取项目素材…</p>}
      {panel?.capabilities && (
        <p className="project-footage-detail">
          {panel.capabilities.ocr === "apple_vision_en" ? "英文硬字幕可识别" : panel.capabilities.ocr ? "画面文字可识别" : "画面文字识别不可用"}
          {files?.some((source) => source.audio_tracks?.length)
            ? (panel.capabilities.asr ? " · 已检测到语音模型" : " · 语音模型未就绪") : ""}
          {" · "}{panel.capabilities.vision ? "已检测到语义图文模型" : "语义图文模型未就绪"}
          。内嵌字幕和章节可直接读取。
        </p>
      )}
      {job && (
        <div className="project-footage-job" role="status">
          <strong>{STATES[job.state]}</strong>
          {active && progress?.current_source && <span>{phase} · {progress.current_source}</span>}
          {progress?.files !== undefined && <span>已处理 {progress.finished_files ?? 0} / {progress.files} 个文件</span>}
          {progress?.total_us ? <span>已分析 {clock(analyzed)}，已读入 {clock(progress.total_us)}</span> : null}
          {job.error && <span>{job.error.message}</span>}
          {Boolean(progress?.failed_files) && <span>{progress?.failed_files} 个文件未完成</span>}
          {Boolean(progress?.failed_chunks) && <span>{progress?.failed_chunks} 个时间段的部分识别失败，可局部重试。</span>}
        </div>
      )}
      {files?.length === 0 && <p>还没有原片。支持 MP4、MOV、MKV、WebM、M4V 和传输流视频。</p>}
      {files && files.length > 0 && (
        <ul className="project-footage-files">
          {files.map((source) => (
            <li key={source.name}>
              <strong>{source.name}</strong>
              <span>{(source.bytes / (1024 * 1024)).toLocaleString(undefined, { maximumFractionDigits: 1 })} MiB
                {source.duration_us ? ` · ${clock(source.duration_us)} · ${source.width}×${source.height} · ${frameRate(source.frame_rate)} fps` : ""}
                {source.codec ? ` · ${source.codec}` : ""}
                {source.audio_tracks ? ` · ${source.audio_tracks.length} 条音轨 · ${source.subtitle_tracks} 条内嵌字幕轨` : ""}
              </span>
              {source.issue && <span>{fileIssue(source.issue)}</span>}
              {Boolean(source.chapters?.length) && (
                <details>
                  <summary>{source.chapters?.length} 个章节</summary>
                  <ol>
                    {source.chapters?.map((chapter, index) => (
                      <li key={`${chapter.range_us[0]}-${index}`}>
                        <time>{clock(chapter.range_us[0])}</time>{" "}{chapter.title || `第 ${index + 1} 章`}
                      </li>
                    ))}
                  </ol>
                </details>
              )}
            </li>
          ))}
        </ul>
      )}
      {truncated && <p>这里只显示先读取的原片，后台分析会处理目录中的全部原片。</p>}
      <p className="project-footage-detail">删除项目时，原片会一同移入作品目录的回收站。</p>
    </DismissibleDialog>
    </div>,
    document.body,
  );
}
