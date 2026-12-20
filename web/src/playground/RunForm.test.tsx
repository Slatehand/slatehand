import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import type {
  PlaygroundAsset,
  PlaygroundCapabilityId,
  PlaygroundCapabilityInfo,
  PlaygroundRun,
} from "../api";
import { CapabilityList } from "./CapabilityList";
import recipeFixture from "../test/playground_recipes.json";
import { playgroundApi } from "./api";
import { RunForm } from "./RunForm";

const CAPABILITIES = recipeFixture.capabilities as PlaygroundCapabilityInfo[];
const NO_ASR = CAPABILITIES.filter(
  (item) => item.recipe?.recipe.capability !== "speech.recognize",
);
const CAPABILITY_IDS = CAPABILITIES.map((item) => item.id);

function asset(
  seed: string,
  mediaType: PlaygroundAsset["media_type"],
  displayName: string,
): PlaygroundAsset {
  const id = seed.repeat(32).slice(0, 32);
  return {
    id,
    media_type: mediaType,
    byte_count: 10,
    sha256: seed.repeat(64).slice(0, 64),
    relative_path: `assets/imported/${seed}.bin`,
    duration_seconds: mediaType.startsWith("image/") ? null : 3,
    origin: { kind: "imported" },
    created_at: "2026-01-01T00:00:00+00:00",
    display_name: displayName,
    content_url: `/api/playground/assets/${id}/content`,
    is_in_use: false,
    usage_reasons: [],
    allowed_actions: ["copy_to_project", "delete"],
  };
}

const imageAsset = asset("1", "image/png", "图片一");
const imageAsset2 = asset("2", "image/jpeg", "图片二");
const wavAsset = asset("3", "audio/wav", "音频一");
const mp4Asset = asset("4", "video/mp4", "视频一");
const FIXTURE_ASSETS = [imageAsset, imageAsset2, wavAsset, mp4Asset];

const run: PlaygroundRun = {
  id: "a".repeat(32),
  capability: "sample_video.fl2va",
  capability_label: "首尾帧视频",
  phase: "submitting",
  progress: 0,
  message: "正在提交首尾帧视频任务。",
  parameters: {},
  input_asset_ids: [],
  seed: 42,
  plugin_id: null,
  plugin_version: null,
  external_id: null,
  output_asset_id: null,
  result: null,
  error_code: null,
  cancellation_requested: false,
  retry_of: null,
  note: null,
  dismissed: false,
  provider: null,
  created_at: "2026-01-01T00:00:00+00:00",
  updated_at: "2026-01-01T00:00:00+00:00",
  recovery: {
    failure_origin: null,
    retry_policy: "wait_same_generation",
    automatic_retry_allowed: false,
  },
  allowed_actions: ["cancel", "set_note"],
};

const receipt = {
  command_id: "c".repeat(64),
  status: "succeeded",
  old_revision: 1,
  new_revision: 2,
  decision_summary: "已提交实验。",
};

function okResponse(value: unknown): Response {
  return { ok: true, status: 200, json: async () => value } as Response;
}

function errorResponse(message: string, status: number): Response {
  return {
    ok: false,
    status,
    json: async () => ({
      error: {
        code: "invalid_request",
        message,
        recoverable: false,
        origin: "request",
        state_changed: false,
        retry_policy: "none",
        automatic_retry_allowed: false,
      },
    }),
  } as Response;
}

function Harness({
  initialCapability,
  assets = FIXTURE_ASSETS,
  onSubmitted = vi.fn(),
  images = [imageAsset.id, imageAsset2.id],
}: {
  initialCapability: PlaygroundCapabilityId;
  assets?: PlaygroundAsset[];
  onSubmitted?: (submitted: PlaygroundRun) => void;
  images?: string[];
}) {
  const [capability, setCapability] =
    useState<PlaygroundCapabilityId>(initialCapability);
  const queue = useRef([...images]);
  return (
    <div>
      <select
        aria-label="切换能力"
        value={capability}
        onChange={(event) =>
          setCapability(event.target.value as PlaygroundCapabilityId)
        }
      >
        {CAPABILITIES.map((item) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </select>
      <RunForm
        capabilities={CAPABILITIES}
        assets={assets}
        selectedCapability={capability}
        onSubmitted={onSubmitted}
        onRequestAsset={(request) => {
          if (request.mediaKind === "image") {
            request.onPick(queue.current.shift() ?? imageAsset.id);
          } else if (request.mediaKind === "audio") {
            request.onPick(wavAsset.id);
          } else {
            request.onPick(mp4Asset.id);
          }
        }}
      />
    </div>
  );
}

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it.each(CAPABILITY_IDS)("%s 表单可以渲染", (capability) => {
  render(<Harness initialCapability={capability} />);
  if (capability === "audio.chorus")
    expect(
      screen.getByRole("heading", { name: "多人配音 TTS" }),
    ).toBeInTheDocument();
  else expect(screen.getByText(capability)).toBeInTheDocument();
  expect(
    screen.getByRole("button", {
      name: capability === "audio.chorus" ? "合成 WAV" : "提交",
    }),
  ).toBeInTheDocument();
});

it("不可用的能力在列表中置灰并提示", () => {
  render(
    <CapabilityList
      capabilities={CAPABILITIES.map((item) =>
        item.id === "sample_image.generate"
          ? { ...item, available: false }
          : item,
      )}
      selected={null}
      onSelect={vi.fn()}
    />,
  );
  const button = screen.getByRole("button", { name: "生图" });
  expect(button).toBeDisabled();
  expect(button).toHaveAttribute("title", "对应模型服务未配置。");
});

it("FL2VA 提交包含全部 6 个键，未选尾帧时为 null", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(okResponse({ receipt, data: { run } }));
  vi.stubGlobal("fetch", fetcher);
  render(<Harness initialCapability="sample_video.fl2va" />);
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), {
    target: { value: "雨夜站台" },
  });
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（首帧）" }));
  fireEvent.click(screen.getByRole("button", { name: "提交" }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  const body = JSON.parse(
    String((fetcher.mock.calls[0][1] as RequestInit).body),
  ) as { arguments: { parameters: Record<string, unknown> } };
  expect(Object.keys(body.arguments.parameters).sort()).toEqual([
    "aspect_ratio",
    "duration_seconds",
    "first_frame_asset_id",
    "last_frame_asset_id",
    "prompt",
    "seed",
  ]);
  expect(body.arguments.parameters.first_frame_asset_id).toBe(imageAsset.id);
  expect(body.arguments.parameters.last_frame_asset_id).toBeNull();
});

it("Ref2VA 预览标签映射，说明为空时禁用提交", async () => {
  render(<Harness initialCapability="sample_video.ref2va" />);
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), {
    target: { value: "角色走入雨中" },
  });
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（首帧）" }));
  fireEvent.click(screen.getByRole("button", { name: "添加附加图片" }));
  fireEvent.click(
    screen.getByRole("button", { name: "从资产选择（附加图片 1）" }),
  );
  fireEvent.click(screen.getByRole("button", { name: "添加参考音频" }));
  fireEvent.click(
    screen.getByRole("button", { name: "从资产选择（参考音频 1）" }),
  );
  await waitFor(() =>
    expect(screen.getByText("<Picture 2>")).toBeInTheDocument(),
  );
  expect(screen.getByText("<Audio 1>")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "提交" })).toBeDisabled();
});

it("轮询带回内容相同的新 capabilities 时，标签映射预览不闪回空态", async () => {
  const preview = vi.mocked(playgroundApi.previewRecipeInputs);
  const props = {
    assets: FIXTURE_ASSETS,
    selectedCapability: "sample_video.ref2va" as PlaygroundCapabilityId,
    onSubmitted: vi.fn(),
    onRequestAsset: (request: { onPick: (id: string) => void }) =>
      request.onPick(imageAsset.id),
  };
  const { rerender } = render(
    <RunForm capabilities={CAPABILITIES} {...props} />,
  );
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（首帧）" }));
  await waitFor(() =>
    expect(screen.getByText("<Picture 2>")).toBeInTheDocument(),
  );
  const calls = preview.mock.calls.length;

  rerender(<RunForm capabilities={structuredClone(CAPABILITIES)} {...props} />);

  expect(screen.getByText("<Picture 2>")).toBeInTheDocument();
  expect(screen.queryByText("还没有选择素材。")).not.toBeInTheDocument();
  await new Promise((resolve) => setTimeout(resolve, 200));
  expect(preview.mock.calls.length).toBe(calls);
});

it("时长不设上限，只拒绝短于 0.2 秒", () => {
  render(<Harness initialCapability="sample_video.fl2va" />);
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), {
    target: { value: "雨夜站台" },
  });
  const duration = screen.getByRole("spinbutton", { name: "时长（秒）" });
  expect(duration).not.toHaveAttribute("max");
  fireEvent.change(duration, { target: { value: "20" } });
  expect(
    screen.queryByText("时长（秒）不能小于 0.2。"),
  ).not.toBeInTheDocument();
  fireEvent.change(duration, { target: { value: "0.1" } });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "时长（秒）不能小于 0.2。",
  );
  expect(screen.getByRole("button", { name: "提交" })).toBeDisabled();
});

it("切换能力再切回来仍然保留草稿", () => {
  render(<Harness initialCapability="sample_video.fl2va" />);
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), {
    target: { value: "保留我" },
  });
  fireEvent.change(screen.getByRole("combobox", { name: "切换能力" }), {
    target: { value: "sample_image.generate" },
  });
  fireEvent.change(screen.getByRole("combobox", { name: "切换能力" }), {
    target: { value: "sample_video.fl2va" },
  });
  expect(screen.getByRole("textbox", { name: "视频提示词" })).toHaveValue(
    "保留我",
  );
});

it("同步能力提交期间显示处理中…", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockImplementation(() => new Promise(() => undefined)),
  );
  render(<Harness initialCapability="audio.trim" />);
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（音频）" }));
  fireEvent.change(screen.getByRole("spinbutton", { name: "截取终点（秒）" }), {
    target: { value: "2" },
  });
  fireEvent.click(screen.getByRole("button", { name: "提交" }));
  expect(
    await screen.findByRole("button", { name: "处理中…" }),
  ).toBeInTheDocument();
});

it("提交失败时显示 Core 返回的原始 message", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(errorResponse("参数不合法：prompt。", 400)),
  );
  render(<Harness initialCapability="sample_video.fl2va" />);
  fireEvent.change(screen.getByRole("textbox", { name: "视频提示词" }), {
    target: { value: "雨夜站台" },
  });
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（首帧）" }));
  fireEvent.click(screen.getByRole("button", { name: "提交" }));
  expect(await screen.findByText("参数不合法：prompt。")).toBeInTheDocument();
});

it("声音克隆按 recipe 渲染、规范化表演参数并保留随机 seed", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(okResponse({ receipt, data: { run } }));
  vi.stubGlobal("fetch", fetcher);
  render(<Harness initialCapability="sample_voice.clone" />);
  fireEvent.change(screen.getByLabelText("朗读文本"), {
    target: { value: "你好" },
  });
  fireEvent.change(screen.getByLabelText("参考音频文字稿"), {
    target: { value: "完整文字稿" },
  });
  fireEvent.change(screen.getByLabelText("表演指示"), {
    target: { value: " 克制 " },
  });
  expect(screen.getByLabelText("表演指示")).toHaveAttribute("maxlength", "200");
  fireEvent.click(
    screen.getByRole("button", { name: "从资产选择（参考音色）" }),
  );
  expect(screen.getByRole("button", { name: "随机" })).toBeEnabled();
  fireEvent.click(screen.getByRole("button", { name: "提交" }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  const body = JSON.parse(
    String((fetcher.mock.calls[0][1] as RequestInit).body),
  );
  expect(body.arguments.parameters).toEqual({
    text: "你好",
    voice_asset_id: wavAsset.id,
    reference_transcript: "完整文字稿",
    performance_instruction: "克制",
    seed: 42,
  });
});

// 标签 fixture 由 Core 生成，表单测试不实现 namespace 计数器。
beforeEach(() => {
  vi.spyOn(playgroundApi, "previewRecipeInputs").mockResolvedValue(
    recipeFixture.reference_preview,
  );
});

it("全景裁切：只请求 pano_view 资产，预设改写 yaw/hfov，提交五个键", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(okResponse({ receipt, data: { run } }));
  vi.stubGlobal("fetch", fetcher);
  const requests: Array<{ requiredAction?: string; mediaTypes?: string[] }> =
    [];
  render(
    <RunForm
      capabilities={CAPABILITIES}
      assets={FIXTURE_ASSETS}
      selectedCapability="image.pano_view"
      onSubmitted={vi.fn()}
      onRequestAsset={(request) => {
        requests.push(request);
        request.onPick(imageAsset.id);
      }}
    />,
  );
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（全景）" }));
  expect(requests[0]?.requiredAction).toBe("pano_view");
  expect(requests[0]?.mediaTypes).toEqual(["image/png", "image/jpeg"]);
  fireEvent.click(screen.getByRole("button", { name: "左 270°" }));
  fireEvent.click(screen.getByRole("button", { name: "hfov 60°" }));
  fireEvent.change(screen.getByRole("spinbutton", { name: "俯仰 pitch" }), {
    target: { value: "-12.5" },
  });
  fireEvent.change(screen.getByRole("combobox", { name: "画面比例" }), {
    target: { value: "9:16" },
  });
  fireEvent.click(screen.getByRole("button", { name: "提交" }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1));
  const body = JSON.parse(
    String((fetcher.mock.calls[0][1] as RequestInit).body),
  ) as { arguments: { capability: string; parameters: unknown } };
  expect(body.arguments.capability).toBe("image.pano_view");
  expect(body.arguments.parameters).toEqual({
    image_asset_id: imageAsset.id,
    yaw_deg: 270,
    pitch_deg: -12.5,
    hfov_deg: 60,
    aspect_ratio: "9:16",
  });
});

it("全景裁切四个方向在 Web 侧依次提交，Core 没有批量接口", async () => {
  const fetcher = vi
    .fn()
    .mockResolvedValue(okResponse({ receipt, data: { run } }));
  vi.stubGlobal("fetch", fetcher);
  const onSubmitted = vi.fn();
  render(
    <Harness initialCapability="image.pano_view" onSubmitted={onSubmitted} />,
  );
  const batch = screen.getByRole("button", { name: "四个方向依次裁切" });
  expect(batch).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "从资产选择（全景）" }));
  fireEvent.click(batch);
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(4));
  const yaws = fetcher.mock.calls.map((call) => {
    const body = JSON.parse(String((call[1] as RequestInit).body)) as {
      name: string;
      arguments: { parameters: { yaw_deg: number; hfov_deg: number } };
    };
    expect(body.name).toBe("playground.submit_run");
    expect(body.arguments.parameters.hfov_deg).toBe(90);
    return body.arguments.parameters.yaw_deg;
  });
  expect(yaws).toEqual([0, 90, 180, 270]);
  await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
});

function setLine(index: number, value: string) {
  fireEvent.change(screen.getByLabelText("声部 " + index + " 台词"), {
    target: { value },
  });
}

it("多人的表演参数直接可编辑，收起声部后保留摘要、时间与参与开关", () => {
  const view = render(<Harness initialCapability="audio.chorus" />);
  expect(screen.queryByText("高级参数")).not.toBeInTheDocument();
  setLine(1, "我在门口。");
  const instruction = screen.getAllByLabelText("表演指示")[0];
  expect(instruction).toBeVisible();
  fireEvent.change(instruction, { target: { value: "轻声" } });
  fireEvent.click(screen.getByRole("button", { name: "收起声部 1" }));
  expect(screen.getAllByLabelText("表演指示")).toHaveLength(1);
  fireEvent.change(screen.getByLabelText("声部 1 开始时间（秒）"), {
    target: { value: "2.3" },
  });
  fireEvent.click(screen.getByRole("switch", { name: "声部 1 参与合成" }));
  view.unmount();
  render(<Harness initialCapability="audio.chorus" />);
  expect(screen.getByText("我在门口。")).toBeVisible();
  expect(screen.getByLabelText("声部 1 开始时间（秒）")).toHaveValue(2.3);
  expect(
    screen.getByRole("switch", { name: "声部 1 参与合成" }),
  ).not.toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: "展开声部 1" }));
  expect(screen.getAllByLabelText("表演指示")[0]).toHaveValue("轻声");
  fireEvent.click(screen.getByText("添加声部"));
  expect(screen.getByLabelText("声部 3 台词")).toHaveFocus();
});

it("插件标记的高级参数无需展开就能编辑", () => {
  const capabilities = structuredClone(CAPABILITIES);
  const recipe = capabilities.find((item) => item.id === "sample_voice.clone")!
    .recipe!.recipe;
  const field = recipe.params.find((p) => p.label === "表演指示")!;
  field.advanced = true;
  render(
    <RunForm
      capabilities={capabilities}
      selectedCapability={recipe.id}
      assets={[]}
      onSubmitted={vi.fn()}
      onRequestAsset={vi.fn()}
    />,
  );
  expect(screen.getByLabelText("表演指示")).toBeVisible();
  expect(screen.queryByText("高级参数")).not.toBeInTheDocument();
});

it("打开原来的共同台词草稿，每个声部可独立编辑，新增声部留空", () => {
  sessionStorage.setItem(
    "slatehand.playground.v1.chorus",
    JSON.stringify({
      text: "一起出发！",
      voices: ["a", "b"].map((id, i) => ({
        id,
        start: String(i),
        included: i === 0,
        recipeId: "sample_voice.clone",
        params: { text: "修改前" },
      })),
    }),
  );
  const view = render(<Harness initialCapability="audio.chorus" />);
  expect(screen.getAllByDisplayValue("一起出发！")).toHaveLength(2);
  setLine(1, "准备好了吗？");
  fireEvent.click(screen.getByText("添加声部"));
  view.unmount();
  render(<Harness initialCapability="audio.chorus" />);
  expect(screen.getByLabelText("声部 1 台词")).toHaveValue("准备好了吗？");
  expect(screen.getByLabelText("声部 2 台词")).toHaveValue("一起出发！");
  expect(screen.getByLabelText("声部 2 开始时间（秒）")).toHaveValue(1);
  expect(
    screen.getByRole("switch", { name: "声部 2 参与合成" }),
  ).not.toBeChecked();
  expect(screen.getByLabelText("声部 3 台词")).toHaveValue("");
});

it("多人配音逐人提交不同台词，独立调时，改台词仅使当前声部失效", async () => {
  const refs = [wavAsset, asset("5", "audio/wav", "参考二")];
  const takes = [
    asset("6", "audio/wav", "人声一"),
    asset("7", "audio/wav", "人声二"),
  ];
  const queued = ["b", "c"].map((id) => ({
    ...run,
    id: id.repeat(32),
    capability: "sample_voice.clone",
    phase: "queued" as const,
  }));
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValueOnce(queued[0])
    .mockResolvedValueOnce(queued[1])
    .mockResolvedValueOnce(run);
  const onSubmitted = vi.fn();
  const picks = [...refs];
  const props = {
    capabilities: NO_ASR,
    selectedCapability: "audio.chorus",
    onSubmitted,
    onRequestAsset: (req: { onPick: (id: string) => void }) =>
      req.onPick(picks.shift()!.id),
  };
  const view = render(<RunForm {...props} assets={refs} />);
  const all = screen.getByText("全部生成 TTS");
  const mix = screen.getByText("合成 WAV");
  expect(all).toBeDisabled();
  const lines = ["准备好了吗？", "出发！"];
  setLine(1, lines[0]);
  fireEvent.click(screen.getByText("添加声部"));
  fireEvent.click(screen.getByRole("button", { name: "移除声部 3" }));
  for (let i = 0; i < 2; i++) {
    fireEvent.click(screen.getAllByLabelText("从资产选择（参考音色）")[i]);
    fireEvent.change(screen.getAllByLabelText("参考音频文字稿")[i], {
      target: { value: "原文" + i },
    });
    fireEvent.change(screen.getAllByLabelText("表演指示")[i], {
      target: { value: "坚定" + i },
    });
  }
  expect(all).toBeDisabled();
  setLine(2, lines[1]);
  expect(all).toBeEnabled();
  fireEvent.change(screen.getByLabelText("声部 2 开始时间（秒）"), {
    target: { value: "0.12" },
  });
  expect(mix).toBeDisabled();
  fireEvent.click(all);
  await waitFor(() => expect(onSubmitted).toHaveBeenCalledWith(queued[1]));
  expect(all).toBeDisabled();
  expect(mix).toBeDisabled();
  expect(submit.mock.calls).toEqual(
    refs.map((ref, i) => [
      "sample_voice.clone",
      {
        text: lines[i],
        reference_transcript: "原文" + i,
        performance_instruction: "坚定" + i,
        seed: 42,
        voice_asset_id: ref.id,
      },
      "声部 " + (i + 1),
    ]),
  );
  const finished = queued
    .map((item, i) => ({
      ...item,
      phase: "succeeded" as const,
      output_asset_id: takes[i].id,
    }))
    .reverse();
  view.rerender(
    <RunForm {...props} runs={finished} assets={[...refs, ...takes]} />,
  );
  expect(screen.getByText("合计 3.120 秒")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("声部 2 开始时间（秒）"), {
    target: { value: "3.25" },
  });
  expect(screen.getByText("合计 6.250 秒")).toBeInTheDocument();
  expect(screen.getByText("混合试听")).toBeEnabled();
  fireEvent.click(mix);
  await waitFor(() => expect(onSubmitted).toHaveBeenCalledWith(run));
  expect(submit.mock.calls[2]).toEqual([
    "audio.chorus",
    {
      tracks: [
        { asset_id: takes[0].id, start_seconds: 0 },
        { asset_id: takes[1].id, start_seconds: 3.25 },
      ],
    },
    null,
  ]);
  setLine(2, "还没准备好。");
  expect(screen.getByLabelText("声部 1 台词")).toHaveValue(lines[0]);
  expect(mix).toBeDisabled();
  expect(screen.getByText("重新生成声部 1")).toBeEnabled();
  expect(screen.getByText("生成声部 2")).toBeEnabled();
  fireEvent.change(screen.getAllByLabelText("表演指示")[0], {
    target: { value: "轻声" },
  });
  expect(screen.getByText("生成声部 1")).toBeEnabled();
});

it("多人配音复用朗读原文，自动转写导入的参考音频，已有干声跳过 TTS", async () => {
  const other = asset("5", "audio/wav", "导入");
  const picks = [wavAsset, other, wavAsset];
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValueOnce({
      ...run,
      phase: "succeeded",
      result: { transcript: "导入原文" },
    })
    .mockResolvedValueOnce({
      ...run,
      phase: "succeeded",
      output_asset_id: other.id,
    });
  render(
    <RunForm
      capabilities={CAPABILITIES}
      assets={[wavAsset, other]}
      runs={[
        {
          ...run,
          capability: "sample_voice.voice_design",
          phase: "succeeded",
          output_asset_id: wavAsset.id,
          parameters: { text: "样音原文" },
        },
      ]}
      selectedCapability="audio.chorus"
      onSubmitted={vi.fn()}
      onRequestAsset={({ onPick }) => onPick(picks.shift()!.id)}
    />,
  );
  setLine(1, "收到！");
  const pick = screen.getAllByLabelText("从资产选择（参考音色）")[0];
  fireEvent.click(pick);
  expect(screen.getByDisplayValue("样音原文")).toBeInTheDocument();
  fireEvent.click(pick);
  expect(screen.queryByDisplayValue("样音原文")).not.toBeInTheDocument();
  expect(await screen.findByDisplayValue("导入原文")).toBeInTheDocument();
  expect(submit.mock.calls[0]).toEqual([
    "sample_asr.transcribe",
    { audio_asset_id: other.id, language: "auto" },
    null,
  ]);
  fireEvent.click(screen.getAllByText("改用已有干声")[1]);
  fireEvent.click(screen.getByLabelText("从资产选择（已有干声）"));
  fireEvent.click(screen.getByText("全部生成 TTS"));
  await waitFor(() => expect(screen.getByText("合成 WAV")).toBeEnabled());
  expect(submit).toHaveBeenCalledTimes(2);
  expect(submit.mock.calls[1][1]).toMatchObject({
    text: "收到！",
    reference_transcript: "导入原文",
    voice_asset_id: other.id,
  });
});

it("不要求文字稿的克隆插件按语义字段提交，部分失败后可单独补生成", async () => {
  const capabilities = structuredClone(CAPABILITIES);
  const recipe = capabilities.find((item) => item.id === "sample_voice.clone")!
    .recipe!.recipe;
  recipe.slots[0].key = "sample";
  recipe.params = recipe.params.filter(
    (field) => field.role !== "voice_transcript",
  );
  recipe.params.find((field) => field.role === "speech_text")!.key = "line";
  const success = {
    ...run,
    phase: "succeeded" as const,
    output_asset_id: wavAsset.id,
  };
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValueOnce(success)
    .mockRejectedValueOnce(new Error("服务暂不可用"))
    .mockResolvedValueOnce(success);
  const onSubmitted = vi.fn();
  render(
    <RunForm
      capabilities={capabilities}
      assets={[wavAsset]}
      selectedCapability="audio.chorus"
      onSubmitted={onSubmitted}
      onRequestAsset={({ onPick }) => onPick(wavAsset.id)}
    />,
  );
  setLine(1, "出发！");
  setLine(2, "等等我。");
  for (const pick of screen.getAllByLabelText("从资产选择（参考音色）"))
    fireEvent.click(pick);
  expect(screen.queryByLabelText("参考音频文字稿")).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("全部生成 TTS"));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "声部 2提交失败。服务暂不可用",
  );
  expect(onSubmitted).toHaveBeenCalledWith(success);
  expect(submit.mock.calls[0][1]).toEqual({
    sample_asset_id: wavAsset.id,
    line: "出发！",
    seed: 42,
    performance_instruction: null,
  });
  expect(screen.getByText("合成 WAV")).toBeDisabled();
  fireEvent.click(screen.getByText("生成声部 2"));
  await waitFor(() => expect(screen.getByText("合成 WAV")).toBeEnabled());
  expect(submit.mock.calls[2][1].line).toBe("等等我。");
  expect(submit.mock.calls.map((call) => call[2])).toEqual([
    "声部 1",
    "声部 2",
    "声部 2",
  ]);
});

it("刷新后按 run ID 恢复声部，关闭的声部保留起点和音频，且不影响混音或批量 TTS", async () => {
  const takes = [
    wavAsset,
    asset("5", "audio/wav", "声部二"),
    asset("6", "audio/wav", "声部三"),
  ];
  const queued = ["a", "b", "c"].map((id) => ({
    ...run,
    id: id.repeat(32),
    capability: "sample_voice.clone",
    phase: "queued" as const,
  }));
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValueOnce(queued[0])
    .mockResolvedValueOnce(queued[1])
    .mockResolvedValueOnce(queued[2])
    .mockResolvedValue(run);
  const props = {
    capabilities: NO_ASR,
    assets: takes,
    selectedCapability: "audio.chorus",
    onSubmitted: vi.fn(),
    onRequestAsset: (req: { onPick: (id: string) => void }) =>
      req.onPick(wavAsset.id),
  };
  const view = render(<RunForm {...props} />);
  fireEvent.click(screen.getByText("添加声部"));
  const lines = ["来了！", "你在哪儿？", "我在门口。"];
  lines.forEach((line, i) => setLine(i + 1, line));
  for (const pick of screen.getAllByLabelText("从资产选择（参考音色）"))
    fireEvent.click(pick);
  for (const input of screen.getAllByLabelText("参考音频文字稿"))
    fireEvent.change(input, { target: { value: "保留原文" } });
  fireEvent.change(screen.getByLabelText("声部 2 开始时间（秒）"), {
    target: { value: "1.3" },
  });
  fireEvent.click(screen.getByText("全部生成 TTS"));
  await waitFor(() =>
    expect(props.onSubmitted).toHaveBeenCalledWith(queued[2]),
  );
  fireEvent.click(screen.getByRole("switch", { name: "声部 2 参与合成" }));
  view.unmount();
  const finished = queued.map((r, i) => ({
    ...r,
    phase: "succeeded" as const,
    output_asset_id: takes[i].id,
  }));
  render(<RunForm {...props} runs={finished} />);
  expect(submit).toHaveBeenCalledTimes(3);
  lines.forEach((line, i) =>
    expect(screen.getByLabelText("声部 " + (i + 1) + " 台词")).toHaveValue(
      line,
    ),
  );
  expect(screen.getAllByDisplayValue("保留原文")).toHaveLength(3);
  expect(screen.getAllByText("生成结果")).toHaveLength(3);
  const second = screen.getByRole("switch", { name: "声部 2 参与合成" });
  expect(second).not.toBeChecked();
  expect(screen.getByText("合计 3.000 秒")).toBeInTheDocument();
  fireEvent.click(screen.getByText("全部归零"));
  fireEvent.click(screen.getByText("合成 WAV"));
  await waitFor(() => expect(props.onSubmitted).toHaveBeenCalledWith(run));
  expect(submit.mock.calls[3]).toEqual([
    "audio.chorus",
    {
      tracks: [
        { asset_id: takes[0].id, start_seconds: 0 },
        { asset_id: takes[2].id, start_seconds: 0 },
      ],
    },
    null,
  ]);
  fireEvent.click(second);
  expect(screen.getByLabelText("声部 2 开始时间（秒）")).toHaveValue(1.3);
  expect(screen.getByText("合计 4.300 秒")).toBeInTheDocument();
  fireEvent.click(second);
  fireEvent.click(screen.getByRole("switch", { name: "声部 3 参与合成" }));
  expect(screen.getByText("合成 WAV")).toBeDisabled();
  expect(screen.getByText("混合试听")).toBeEnabled();
  fireEvent.click(screen.getByRole("switch", { name: "声部 1 参与合成" }));
  expect(screen.getByText("混合试听")).toBeDisabled();
  fireEvent.click(second);
  fireEvent.click(screen.getByText("全部生成 TTS"));
  await waitFor(() => expect(submit).toHaveBeenCalledTimes(5));
  expect(submit.mock.calls[4][2]).toBe("声部 2");
  expect(submit.mock.calls[4][1].text).toBe(lines[1]);
});

it("刷新后恢复手选的第零帧，已删除的视频不能继续提交", async () => {
  vi.spyOn(playgroundApi, "videoFrameInfo").mockResolvedValue({
    frame_count: 30,
    default_frame_index: 25,
    duration_seconds: 1,
  });
  const view = render(<Harness initialCapability="video.extract_frame" />);
  fireEvent.click(screen.getByLabelText("从资产选择（视频）"));
  await waitFor(() => expect(screen.getByLabelText("帧号")).toHaveValue(25));
  fireEvent.change(screen.getByLabelText("帧号"), { target: { value: "0" } });
  view.unmount();
  const restored = render(<Harness initialCapability="video.extract_frame" />);
  await waitFor(() => expect(screen.getByLabelText("帧号")).toBeEnabled());
  expect(screen.getByLabelText("帧号")).toHaveValue(0);
  restored.unmount();
  render(<Harness initialCapability="video.extract_frame" assets={[]} />);
  expect(
    screen.getByText("部分输入素材已删除，已清空对应槽位"),
  ).toBeInTheDocument();
  expect(screen.getByText("提交")).toBeDisabled();
});

function transcription(transcript: string): PlaygroundRun {
  return {
    ...run,
    capability: "sample_asr.transcribe",
    phase: "succeeded",
    input_asset_ids: [wavAsset.id],
    result: { transcript },
  };
}

it("克隆自动转写并保留识别期间修改的朗读文本，刷新不再提交", async () => {
  let complete!: (value: PlaygroundRun) => void;
  const submit = vi.spyOn(playgroundApi, "submitRun").mockImplementation(
    () =>
      new Promise((resolve) => {
        complete = resolve;
      }),
  );
  const view = render(<Harness initialCapability="sample_voice.clone" />);
  fireEvent.click(screen.getByLabelText("从资产选择（参考音色）"));
  expect(screen.getByText("正在转写参考音频…")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("朗读文本"), {
    target: { value: "要朗读的内容" },
  });
  await act(async () => complete(transcription("参考录音的内容")));
  expect(screen.getByLabelText("参考音频文字稿")).toHaveValue("参考录音的内容");
  expect(screen.getByLabelText("朗读文本")).toHaveValue("要朗读的内容");
  expect(screen.getByText("提交")).toBeEnabled();
  view.unmount();
  render(<Harness initialCapability="sample_voice.clone" />);
  expect(screen.getByLabelText("参考音频文字稿")).toHaveValue("参考录音的内容");
  expect(submit).toHaveBeenCalledTimes(1);
});

it("克隆更换参考、手填文字稿后忽略晚到的转写结果", async () => {
  const other = asset("5", "audio/wav", "另一段录音");
  const picks = [wavAsset, other];
  const requests: Array<(run: PlaygroundRun) => void> = [];
  vi.spyOn(playgroundApi, "submitRun").mockImplementation(
    () => new Promise((resolve) => requests.push(resolve)),
  );
  render(
    <RunForm
      capabilities={CAPABILITIES}
      assets={picks.slice()}
      selectedCapability="sample_voice.clone"
      onSubmitted={vi.fn()}
      onRequestAsset={({ onPick }) => onPick(picks.shift()!.id)}
    />,
  );
  const pick = screen.getByLabelText("从资产选择（参考音色）");
  fireEvent.click(pick);
  fireEvent.click(pick);
  const field = screen.getByLabelText("参考音频文字稿");
  await act(async () => requests[0](transcription("旧录音")));
  expect(field).toHaveValue("");
  expect(screen.getByText("正在转写参考音频…")).toBeInTheDocument();
  fireEvent.change(field, { target: { value: "已校对的文字" } });
  await act(async () => requests[1](transcription("另一段录音")));
  expect(field).toHaveValue("已校对的文字");
  expect(screen.queryByText("正在转写参考音频…")).not.toBeInTheDocument();
});

it("多人克隆同一段音频只发一次转写，结果按声部独立回填", async () => {
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValue(transcription("同一录音"));
  render(<Harness initialCapability="audio.chorus" />);
  for (const pick of screen.getAllByLabelText("从资产选择（参考音色）"))
    fireEvent.click(pick);
  const fields = screen.getAllByLabelText("参考音频文字稿");
  fireEvent.change(fields[0], { target: { value: "第一个手填" } });
  await waitFor(() => expect(fields[1]).toHaveValue("同一录音"));
  expect(fields[0]).toHaveValue("第一个手填");
  expect(submit).toHaveBeenCalledTimes(1);
});

it("识别失败后允许重试，识别不可用时仍可手填", async () => {
  const submit = vi
    .spyOn(playgroundApi, "submitRun")
    .mockResolvedValueOnce({
      ...run,
      phase: "failed",
      message: "语音识别暂不可用",
    })
    .mockResolvedValueOnce(transcription("再次尝试"));
  const props = {
    assets: [wavAsset],
    selectedCapability: "sample_voice.clone",
    onSubmitted: vi.fn(),
    onRequestAsset: ({ onPick }: { onPick: (id: string) => void }) =>
      onPick(wavAsset.id),
  };
  const view = render(<RunForm {...props} capabilities={CAPABILITIES} />);
  fireEvent.click(screen.getByLabelText("从资产选择（参考音色）"));
  expect(await screen.findByText("语音识别暂不可用")).toBeInTheDocument();
  fireEvent.click(screen.getByText("重试转写"));
  expect(await screen.findByDisplayValue("再次尝试")).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("清除（参考音色）"));
  view.rerender(<RunForm {...props} capabilities={NO_ASR} />);
  fireEvent.click(screen.getByLabelText("从资产选择（参考音色）"));
  expect(screen.getByLabelText("参考音频文字稿")).toHaveValue("");
  expect(screen.queryByText("转写参考音频")).not.toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("参考音频文字稿"), {
    target: { value: "手填即可" },
  });
  expect(submit).toHaveBeenCalledTimes(2);
});

it("克隆复用相同素材的转写历史", () => {
  const submit = vi.spyOn(playgroundApi, "submitRun");
  render(
    <RunForm
      capabilities={CAPABILITIES}
      assets={[wavAsset]}
      runs={[transcription("已有转写")]}
      selectedCapability="sample_voice.clone"
      onSubmitted={vi.fn()}
      onRequestAsset={({ onPick }) => onPick(wavAsset.id)}
    />,
  );
  fireEvent.click(screen.getByLabelText("从资产选择（参考音色）"));
  expect(screen.getByLabelText("参考音频文字稿")).toHaveValue("已有转写");
  expect(submit).not.toHaveBeenCalled();
});
