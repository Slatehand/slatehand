import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ProjectFootage } from "./ProjectFootage";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

it("发现当前项目录像后可一步初始化并分析", async () => {
  const requests: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (path: string, init: RequestInit) => {
    expect(path).toBe("/api/projects/current/structured-director/footage/project_panel");
    const { action } = JSON.parse(String(init.body)) as { action: string };
    requests.push(action);
    if (action === "open") return Response.json({ opened: true });
    if (action === "initialize") {
      return Response.json({
        state: "preparing", can_open_directory: true, message: "正在检查本机索引",
      });
    }
    return Response.json({
      state: "uninitialized", can_open_directory: true,
      files: requests.filter((item) => item === "refresh").length === 1 ? [] : [{
        name: "game.mp4", bytes: 24 * 1024 * 1024, duration_us: 45_000_000,
        width: 1920, height: 1080, frame_rate: "24/1", audio_tracks: [],
        subtitle_tracks: 0,
        chapters: [{ title: "The Station", range_us: [0, 45_000_000] }],
      }],
    });
  }));
  render(<ProjectFootage projectId="current" />);
  fireEvent.click(screen.getByRole("button", { name: "实录素材" }));
  const analyze = await screen.findByRole("button", { name: "初始化并开始分析" });
  expect(analyze).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "打开原片文件夹" }));
  expect(requests).toEqual(["refresh", "open"]);
  await screen.findByRole("button", { name: "刷新原片" });
  await vi.waitFor(() => expect(screen.getByRole("button", { name: "刷新原片" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "刷新原片" }));
  expect(await screen.findByText("game.mp4")).toBeVisible();
  expect(screen.getByText("1 个章节")).toBeVisible();
  expect(screen.getByText(/0 条音轨/)).toBeVisible();
  fireEvent.click(analyze);
  expect(await screen.findByText("正在检查本机索引")).toBeVisible();
  expect(requests).toEqual(["refresh", "open", "refresh", "initialize"]);
});

it("空闲和关闭后发现 Agent 作业，状态轮询不重复探测原片", async () => {
  vi.useFakeTimers();
  const calls: string[] = [];
  const ready = { state: "ready", can_open_directory: true };
  const running = {
    state: "running",
    progress: {
      files: 1, total_us: 25_200_000_000, timed_files: 1, indexed_us: 120_000_000,
      phase: "analyzing", current_source: "recording.mp4",
    },
  };
  let job: unknown = { state: "done", outcome: "complete", progress: {} };
  vi.stubGlobal("fetch", vi.fn(async (_: string, init: RequestInit) => {
    const { action } = JSON.parse(String(init.body));
    calls.push(action);
    const files = action === "refresh" ? [{ name: "recording.mp4", bytes: 2048 }] : undefined;
    return Response.json({ ...ready, files, job });
  }));
  render(<ProjectFootage projectId="current" />);
  fireEvent.click(screen.getByRole("button", { name: "实录素材" }));
  await act(async () => {});
  expect(screen.getByText("分析完成")).toBeVisible();

  job = running;
  await act(() => vi.advanceTimersByTimeAsync(4500));
  expect((screen.getByRole("progressbar", { name: "原片分析进度" }) as HTMLProgressElement).value).toBeCloseTo(0.48, 2);
  expect(screen.getByText("已分析 00:02:00 / 07:00:00")).toBeVisible();
  expect(screen.getByText("0.4%")).toBeVisible();
  expect(screen.getByText("正在分析原片 · recording.mp4")).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  job = {
    state: "failed",
    error: { message: "没有成功分析任何片段。" },
    progress: {
      files: 1, finished_files: 1, failed_files: 1,
      failures: [{ origin: "sample", source_name: "recording.mp4", code: "decode_failed", message: "本机 FFmpeg 未能解码原片。" }],
    },
  };
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(screen.getByRole("button", { name: /实录素材.*分析失败/ })).toBeVisible();

  fireEvent.click(screen.getByRole("button", { name: /实录素材.*分析失败/ }));
  await act(async () => {});
  expect(screen.getByText(/FFmpeg 未能解码原片/)).toBeVisible();
  expect(screen.getByRole("button", { name: "继续或重试分析" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "开始分析" })).not.toBeInTheDocument();
  expect(screen.queryByText("没有成功分析任何片段。")).not.toBeInTheDocument();
  expect(calls).toEqual(["refresh", "status", "status", "status"]);
});

it("手动刷新优先于悬而未决的状态轮询，并可重试外部作业", async () => {
  vi.useFakeTimers();
  let finishStatus: ((value: Response) => void) | undefined;
  let pendingSignal: AbortSignal | null | undefined;
  let refreshes = 0;
  vi.stubGlobal("fetch", vi.fn(async (_: string, init: RequestInit) => {
    const { action } = JSON.parse(String(init.body));
    const ready = { state: "ready", can_open_directory: true };
    if (action === "status") {
      pendingSignal = init.signal;
      return new Promise<Response>((resolve) => { finishStatus = resolve; });
    }
    refreshes++;
    if (refreshes === 1) return Response.json({ ...ready, files: [] });
    return Response.json({
      ...ready, files: [],
      job: { state: "failed", progress: { files: 1, failed_files: 1 } },
    });
  }));
  render(<ProjectFootage projectId="current" />);
  fireEvent.click(screen.getByRole("button", { name: "实录素材" }));
  await act(async () => {});
  expect(screen.getByText(/还没有原片/)).toBeVisible();
  await act(() => vi.advanceTimersByTimeAsync(4500));
  expect(pendingSignal?.aborted).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "刷新原片" }));
  await act(async () => {
    finishStatus?.(Response.json({ state: "uninitialized", can_open_directory: true }));
  });
  expect(pendingSignal?.aborted).toBe(true);
  expect(screen.getByRole("button", { name: "继续或重试分析" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "初始化并开始分析" })).not.toBeInTheDocument();
});
