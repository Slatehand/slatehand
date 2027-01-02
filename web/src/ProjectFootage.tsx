import { useCallback, useEffect, useRef, useState } from "react";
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
  outcome?: "complete" | "partial";
  progress: {
    files?: number;
    finished_files?: number;
    total_us?: number;
    timed_files?: number;
    indexed_us?: number;
    reused_us?: number;
    failed_files?: number;
    failed_chunks?: number;
    issues?: string[];
    current_source?: string;
    phase?: "enumerating" | "probing" | "fingerprinting" | "analyzing";
    failures?: { origin: string; code: string; source_name?: string; message?: string }[];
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
  failed: "分析失败",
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

const PHASES = {
  enumerating: "正在查找原片",
  probing: "正在读取原片信息",
  fingerprinting: "正在核对原片",
  analyzing: "正在分析原片",
};

const CHUNK_ISSUES: Record<string, string> = {
  subtitle_track_unreadable: "内嵌字幕读取失败",
  ocr_failed: "画面文字识别失败",
  asr_failed: "语音识别失败",
  visual_embedding_failed: "图文分析失败",
  visual_sampling_mismatch: "原片抽帧不完整",
};

function measure(job: Job) {
  const progress = job.progress;
  const analyzed = (progress.indexed_us ?? 0) + (progress.reused_us ?? 0);
  const total = progress.files ?? 0;
  const timed = progress.timed_files ?? (total === 1 && progress.total_us ? 1 : 0);
  const completed = Math.max(0, (progress.finished_files ?? 0) - (progress.failed_files ?? 0));
  const durationKnown = !!progress.total_us && timed === total;
  // Use the file count throughout multi-file jobs so the percentage stays on one scale.
  const timeBased = durationKnown && total === 1;
  const denominator = timeBased ? progress.total_us! : total;
  const numerator = timeBased ? analyzed : completed;
  const percent = denominator ? Math.min(numerator / denominator, 1) * 100 : undefined;
  return { analyzed, durationKnown, completed, total, percent };
}

function formatPercent(value: number) {
  if (value > 0 && value < 0.1) return "<0.1%";
  return `${(Math.floor(value * 10) / 10).toFixed(1)}%`;
}

function Progress({ job }: { job: Job }) {
  const { progress } = job;
  const active = job.state === "queued" || job.state === "running";
  const { analyzed, durationKnown, completed, total, percent } = measure(job);
  const phase = progress.phase ? PHASES[progress.phase] : active ? "正在准备分析" : undefined;
  const failures = progress.failures ?? [];
  const failedFiles = progress.failed_files ?? 0;
  return (
    <div className="project-footage-job" role="status">
      <div className="project-footage-job-heading">
        <strong>{job.outcome === "partial" ? "分析部分完成" : STATES[job.state]}</strong>
        {percent !== undefined && <span>{formatPercent(percent)}</span>}
      </div>
      {(active || percent !== undefined) && (
        <progress aria-label="原片分析进度" max={100} value={percent} />
      )}
      {active && phase && <span>{phase}{progress.current_source ? ` · ${progress.current_source}` : ""}</span>}
      {durationKnown && <span>已分析 {clock(analyzed)} / {clock(progress.total_us!)}</span>}
      {!durationKnown && analyzed > 0 && <span>已分析 {clock(analyzed)}</span>}
      {total > 0 && <span>已完成 {completed} / {total} 个原片</span>}
      {job.error && !failures.length && <span className="project-footage-failure">{job.error.message}</span>}
      {failedFiles > 1 && <span>{failedFiles} 个原片未完成。</span>}
      {Boolean(progress.failed_chunks) && <span>{progress.failed_chunks} 个时间段的部分识别失败，可重试。</span>}
      {failures.length > 0 && (
        <ul className="project-footage-failures">
          {failures.map((failure) => (
            <li key={failure.origin}>{failure.source_name && `${failure.source_name} · `}
              {failure.message ?? fileIssue(failure.code)}
            </li>
          ))}
        </ul>
      )}
      {Boolean(progress.issues?.length) && (
        <span>{progress.issues?.map((issue) => CHUNK_ISSUES[issue] ?? "部分素材处理失败").join("、")}</span>
      )}
    </div>
  );
}

export function ProjectFootage({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false);
  const [panel, setPanel] = useState<Panel>();
  const [files, setFiles] = useState<Source[]>();
  const [truncated, setTruncated] = useState(false);
  const [error, setError] = useState("");
  const [statusError, setStatusError] = useState("");
  const [busy, setBusy] = useState(false);
  const current = useRef<{ controller: AbortController; action: Action } | null>(null);
  const path = `/api/projects/${projectId}/structured-director/footage/project_panel`;

  const send = useCallback(async (action: Action) => {
    if (current.current) {
      if (action === "status" || current.current.action !== "status") return;
      current.current.controller.abort();
    }
    const controller = new AbortController();
    current.current = { controller, action };
    if (action !== "status") {
      setBusy(true);
      setError("");
    }
    try {
      const data = await request<Panel>(path, (value) => {
        if (!value || typeof value !== "object" || !(action === "open" ? "opened" in value : "state" in value)) {
          throw new Error("服务端返回了无法识别的实录素材状态。");
        }
        return value as Panel;
      }, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ action }),
        signal: controller.signal,
      });
      if (controller.signal.aborted || action === "open") return;
      setStatusError("");
      setPanel(data);
      if (data.files) {
        setFiles(data.files);
        setTruncated(Boolean(data.truncated));
      }
    } catch (reason: unknown) {
      if (!controller.signal.aborted) {
        const message = reason instanceof Error ? reason.message : "暂时无法读取实录素材。";
        (action === "status" ? setStatusError : setError)(message);
      }
    } finally {
      if (current.current?.controller === controller) {
        current.current = null;
        if (action !== "status") setBusy(false);
      }
    }
  }, [path]);

  useEffect(() => () => {
    current.current?.controller.abort();
    current.current = null;
  }, [path]);

  const job = panel?.job;
  const active = job?.state === "queued" || job?.state === "running";
  const preparing = panel?.state === "preparing";
  useEffect(() => {
    let timer: number | undefined;
    let stopped = false;
    const delay = active || preparing ? 2000 : open ? 4500 : 9000;
    function schedule(wait: number) {
      window.clearTimeout(timer);
      if (stopped || document.hidden) return;
      timer = window.setTimeout(async () => {
        await send("status");
        schedule(delay);
      }, wait);
    }
    const visibility = () => schedule(0);
    document.addEventListener("visibilitychange", visibility);
    schedule(delay);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [active, open, preparing, send]);

  function openPanel() {
    setOpen(true);
    void send(!files?.length ? "refresh" : "status");
  }

  const retry = job?.state === "failed" || job?.state === "paused" || job?.outcome === "partial";
  const percent = job ? measure(job).percent : undefined;
  const badge = preparing ? "准备中" : active && job
    ? (percent === undefined ? STATES[job.state] : `${STATES[job.state]} ${formatPercent(percent)}`)
    : job?.state === "failed" ? "分析失败" : job?.outcome === "partial" ? "部分完成"
    : job?.state === "paused" ? "已暂停" : undefined;

  return <>
    <button className="asset-center-trigger project-footage-trigger" type="button" onClick={openPanel}>
      实录素材{badge && <span aria-live="polite" className={retry ? "project-footage-failure" : ""}>{badge}</span>}
    </button>
    {open && createPortal(
      <div className="project-footage-backdrop">
        <DismissibleDialog className="project-footage" onClose={() => setOpen(false)} aria-label="实录素材" aria-modal="true">
          <header className="project-footage-header">
            <h2>实录素材</h2>
            <button type="button" className="secondary-button" onClick={() => setOpen(false)}>关闭</button>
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
              <button
                type="button"
                className="primary-button"
                disabled={busy || active || (!retry && !files?.length)}
                onClick={() => send(retry ? "retry" : "start")}
              >
                {retry ? "继续或重试分析" : "开始分析"}
              </button>
            )}
          </div>
          {(error || statusError) && <p role="alert">{error || statusError}</p>}
          {panel?.message && <p role="status">{panel.message}</p>}
          {!panel && !error && !statusError && <p role="status">正在读取项目素材…</p>}
          {panel?.capabilities && (
            <p className="project-footage-detail">
              {panel.capabilities.ocr === "apple_vision_en" ? "英文硬字幕可识别" : panel.capabilities.ocr ? "画面文字可识别" : "画面文字识别不可用"}
              {files?.some((source) => source.audio_tracks?.length)
                ? (panel.capabilities.asr ? " · 已检测到语音模型" : " · 语音模型未就绪") : ""}
              {" · "}{panel.capabilities.vision ? "已检测到语义图文模型" : "语义图文模型未就绪"}
              。内嵌字幕和章节可直接读取。
            </p>
          )}
          {job && <Progress job={job} />}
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
    )}
  </>;
}
