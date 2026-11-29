import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ProjectAsset } from "../api";
import { SubtitleSettingsControl } from "./SubtitleSettingsControl";

afterEach(() => vi.unstubAllGlobals());

it("按项目画幅预览未保存样式并从资产库切换背景", async () => {
  const projectId = "a".repeat(32);
  const asset: ProjectAsset = {
    id: "b".repeat(32),
    media_type: "image/png",
    image_category: null,
    byte_count: 1024,
    duration_seconds: null,
    display_name: "院落.png",
    content_url: "/image.png",
    is_in_use: false,
    usage_reasons: [],
    retains_derived_assets_on_delete: false,
    allowed_actions: [],
  };
  const style = {
    font_family: "sans-serif",
    font_size: 48,
    color: "#FFFFFF",
    outline_color: "#000000",
    outline_width: 3,
    bottom_margin: 56,
  };
  const requests = vi.fn(async (url: string, options?: RequestInit) => {
    if (url.endsWith("/preview")) return new Response(new Blob(["preview"], { type: "image/png" }));
    if (!options?.method) return Response.json({ fonts: [], style });
    throw new Error("预览不应保存样式");
  });
  const NativeURL = URL;
  vi.stubGlobal("URL", class extends NativeURL {
    static createObjectURL = () => "blob:preview";
    static revokeObjectURL = () => {};
  });
  vi.stubGlobal("fetch", requests);
  render(<SubtitleSettingsControl projectId={projectId} aspectRatio="9:16" images={[asset]} />);
  const details = screen.getByText("字幕设置").closest("details")!;
  details.open = true;
  fireEvent(details, new Event("toggle"));

  const region = await screen.findByRole("region", { name: "字幕预览" });
  expect(within(region).getByText("9:16")).toBeVisible();
  expect(within(region).getByText("黑色背景")).toBeVisible();
  expect(await within(region).findByAltText("当前字幕样式")).toBeVisible();
  const lastPreview = () => {
    const request = requests.mock.calls.filter(([url]) => url.endsWith("/preview")).at(-1);
    return request ? JSON.parse(String(request[1]?.body)) : undefined;
  };
  expect(lastPreview()).toEqual({ project_id: projectId, background_asset_id: null, style });

  fireEvent.change(screen.getByRole("spinbutton", { name: "字号" }), { target: { value: "62" } });
  fireEvent.click(within(region).getByRole("button", { name: "选择背景图片" }));
  const picker = await screen.findByRole("dialog", { name: "选择字幕预览背景" });
  fireEvent.click(within(picker).getByRole("button", { name: "选择 院落.png" }));
  await waitFor(() => expect(lastPreview()).toEqual({
    project_id: projectId,
    background_asset_id: asset.id,
    style: { ...style, font_size: 62 },
  }));

  fireEvent.click(within(region).getByRole("button", { name: "恢复黑底" }));
  await waitFor(() => expect(lastPreview()?.background_asset_id).toBeNull());
  expect(requests.mock.calls.every(([, options]) => options?.method !== "PUT")).toBe(true);
});
