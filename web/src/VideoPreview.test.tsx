import { act, fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

import { AudioPlayer } from "./AudioPlayer";
import { VideoPreview } from "./VideoPreview";

it("只在视频进入视口附近时预加载，播放期间保留同一播放器", () => {
  type VisibilityCallback = (entries: { isIntersecting: boolean }[]) => void;
  let notify!: VisibilityCallback;
  const disconnect = vi.fn();
  vi.stubGlobal("IntersectionObserver", class {
    constructor(callback: VisibilityCallback) { notify = callback; }
    observe() {}
    disconnect = disconnect;
  });
  try {
    const view = render(<VideoPreview src="/clip.mp4" controls />);
    const video = view.container.querySelector("video")!;
    expect(video.preload).toBe("none");
    const intersect = (isIntersecting: boolean) => act(() => {
      notify([{ isIntersecting }]);
    });
    intersect(false);
    expect(video.preload).toBe("none");
    intersect(true);
    expect(video.preload).toBe("metadata");
    expect(disconnect).toHaveBeenCalledOnce();
    expect(view.container.querySelector("video")).toBe(video);
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each([
  ["audio", <AudioPlayer src="/clip.wav" label="样片" />],
  ["video", <VideoPreview src="/clip.mp4" aria-label="样片" controls />],
])("在 %s 播放条显示十分之一秒并支持键盘定位", (tag, player) => {
  const {container} = render(player);
  const media = container.querySelector(tag) as HTMLMediaElement;
  const seek = screen.getByRole("slider", {name: "样片 播放进度"});
  expect(media.controls).toBe(false);
  expect(seek).toBeDisabled();

  Object.defineProperty(media, "duration", {value: 65.74, configurable: true});
  fireEvent.loadedMetadata(media);
  media.currentTime = 2.3;
  fireEvent.timeUpdate(media);
  expect(seek).toHaveAttribute("aria-valuetext", "0:02.3 / 1:05.7");

  fireEvent.keyDown(seek, {key: "ArrowRight"});
  expect(media.currentTime).toBe(2.4);
  fireEvent.keyDown(seek, {key: "ArrowLeft"});
  expect(media.currentTime).toBe(2.3);
  fireEvent.change(seek, {target: {value: "65.74"}});
  expect(media.currentTime).toBe(65.74);
  expect(seek).toHaveValue("65.74");
});
