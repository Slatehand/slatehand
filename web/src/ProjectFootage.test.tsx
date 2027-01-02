import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ProjectFootage } from "./ProjectFootage";

afterEach(() => vi.unstubAllGlobals());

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
  render(<ProjectFootage projectId="current" onClose={vi.fn()} />);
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
