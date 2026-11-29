import { request, SlatehandApiError } from "../api";
import { isRecord, parseError } from "./validation";

export type SubtitleMode = "off" | "separate" | "burn";

export interface SubtitleStyle {
  font_family: string;
  font_size: number;
  color: string;
  outline_color: string;
  outline_width: number;
  bottom_margin: number;
}

interface SubtitleSettingsView {
  style: SubtitleStyle;
  fonts: string[];
}

function parseSubtitleSettings(value: unknown): SubtitleSettingsView {
  if (!isRecord(value) || !isRecord(value.style) || !Array.isArray(value.fonts)) {
    throw new Error("服务端返回了无法识别的字幕设置。");
  }
  const { style, fonts } = value;
  if (
    !fonts.every((font): font is string => typeof font === "string") ||
    typeof style.font_family !== "string" ||
    typeof style.color !== "string" ||
    typeof style.outline_color !== "string" ||
    typeof style.font_size !== "number" ||
    typeof style.outline_width !== "number" ||
    typeof style.bottom_margin !== "number"
  ) {
    throw new Error("服务端返回了无法识别的字幕设置。");
  }
  return {
    style: {
      font_family: style.font_family,
      font_size: style.font_size,
      color: style.color,
      outline_color: style.outline_color,
      outline_width: style.outline_width,
      bottom_margin: style.bottom_margin,
    },
    fonts,
  };
}

export const subtitleSettingsApi = {
  read: () => request("/api/settings/subtitles", parseSubtitleSettings),
  save: (style: SubtitleStyle) =>
    request("/api/settings/subtitles", parseSubtitleSettings, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ style }),
    }),
  fontUrl: "/api/settings/subtitles/font",
  preview: async (
    style: SubtitleStyle,
    projectId: string | null,
    backgroundAssetId: string | null,
    signal: AbortSignal,
  ) => {
    const response = await fetch("/api/settings/subtitles/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ style, project_id: projectId, background_asset_id: backgroundAssetId }),
      signal,
    });
    if (!response.ok) throw new SlatehandApiError(parseError(await response.json()));
    return response.blob();
  },
};

export async function downloadSceneSubtitles(contentUrl: string, videoName: string) {
  const response = await fetch(contentUrl.replace(/\/content$/, "/subtitles.srt"), {
    credentials: "same-origin",
  });
  if (!response.ok) throw new SlatehandApiError(parseError(await response.json()));
  const objectUrl = URL.createObjectURL(await response.blob());
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = videoName.replace(/\.mp4$/i, "") + ".srt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}
