import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { ProjectAsset } from "../api";
import { AudioTrimDialog } from "./AudioTrimDialog";

const duration = 4 + 1367 / 44100;
const asset: ProjectAsset = {
  id: "c".repeat(32), media_type: "audio/wav", image_category: null,
  byte_count: 4096, duration_seconds: duration, content_url: "/recording.wav",
  is_in_use: false, usage_reasons: [], retains_derived_assets_on_delete: false,
  allowed_actions: ["audio_trim"],
};

function openDialog() {
  const onTrim = vi.fn().mockResolvedValue(false);
  const {container} = render(<AudioTrimDialog asset={asset} duration={duration}
    busy={false} onTrim={onTrim} onClose={vi.fn()} />);
  return {
    audio: container.querySelector("audio")!,
    start: screen.getByLabelText("截取开始时间"),
    end: screen.getByLabelText("截取结束时间"),
    save: screen.getByRole("button", {name: "创建截取副本"}),
    onTrim,
  };
}

it("可直接截到非整百分秒的末尾，提交失败保留选段，重置恢复完整时长", async () => {
  const {start, end, save, onTrim} = openDialog();
  expect(save).toBeDisabled();
  fireEvent.change(start, {target: {value: "0.123"}});
  expect(end).toBeValid();
  fireEvent.click(save);
  await waitFor(() => expect(onTrim).toHaveBeenCalledWith(asset.id, {
    start_seconds: 0.123, end_seconds: duration,
  }));
  expect(start).toHaveValue(0.123);
  for (const value of ["", "-1", "0.123", "0.1", "5"]) {
    fireEvent.change(end, {target: {value}});
    expect(save).toBeDisabled();
  }
  fireEvent.click(screen.getByRole("button", {name: "重置范围"}));
  expect(start).toHaveValue(0);
  expect(end).toHaveValue(duration);
  expect(save).toBeDisabled();
});

it("从播放器标记起止点，试听从起点播放并在终点停止，不写入项目", () => {
  const {audio, start, end, onTrim} = openDialog();
  audio.play = vi.fn().mockResolvedValue(undefined);
  audio.pause = vi.fn();
  audio.currentTime = 0.723;
  fireEvent.click(screen.getByRole("button", {name: "用当前位置作为开始"}));
  audio.currentTime = 2.456;
  fireEvent.click(screen.getByRole("button", {name: "用当前位置作为结束"}));
  expect(start).toHaveValue(0.723);
  expect(end).toHaveValue(2.456);
  fireEvent.click(screen.getByRole("button", {name: "试听选段"}));
  expect(audio.currentTime).toBe(0.723);
  expect(audio.play).toHaveBeenCalledOnce();
  audio.currentTime = 2.4;
  fireEvent.timeUpdate(audio);
  expect(audio.pause).not.toHaveBeenCalled();
  audio.currentTime = 2.456;
  fireEvent.timeUpdate(audio);
  expect(audio.pause).toHaveBeenCalledOnce();
  expect(screen.getByRole("button", {name: "试听选段"})).toBeEnabled();
  expect(onTrim).not.toHaveBeenCalled();
});
