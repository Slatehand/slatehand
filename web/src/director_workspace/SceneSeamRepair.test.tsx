import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import type { Scene } from "../api";
import { SceneSeamRepair } from "./SceneSeamRepair";
import type { WorkspaceFlatProps } from "./contracts";

it("lets the director preview and adopt a repair separately from generating it", async () => {
  const id = "seam-candidate";
  const scene = {
    id: "scene",
    seam_repairs: [{
      right_segment_id: "right", source_asset_ids: ["left-video", "right-video"],
      generation_ids: [id], selected_generation_id: null,
      outdated: false, can_generate: true, insufficient_context: false, seam_blend: true,
    }],
  } as Scene;
  const generate = vi.fn(async () => true);
  const choose = vi.fn(async () => true);
  const preview = vi.fn(async () => new Blob(["video"]));
  const original = URL.createObjectURL;
  const revoke = URL.revokeObjectURL;
  const pause = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  URL.createObjectURL = vi.fn(() => "blob:seam");
  URL.revokeObjectURL = vi.fn();
  try {
    const props = {
      busy: false,
      snapshot: { generations: [{ id, phase: "succeeded" }] },
      onGenerateSeamRepair: generate,
      onChooseSeamRepair: choose,
      onPreviewSeam: preview,
    } as unknown as WorkspaceFlatProps;
    const view = render(<SceneSeamRepair {...props} scene={scene} index={1} rightId="right" />);
    fireEvent.click(screen.getByRole("button", { name: /修复接缝/ }));
    const adopt = screen.getByRole("button", { name: "用于 Scene 成片" });
    await waitFor(() => expect(adopt).toBeEnabled());
    expect(preview).toHaveBeenCalledWith("scene", "right", null, expect.any(AbortSignal));
    expect(preview).toHaveBeenCalledWith("scene", "right", id, expect.any(AbortSignal));
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "再生成一版" }));
    expect(generate).toHaveBeenCalledWith("scene", "right");
    fireEvent.click(adopt);
    expect(choose).toHaveBeenCalledWith("scene", "right", id);
    scene.seam_repairs![0].selected_generation_id = id;
    view.rerender(<SceneSeamRepair {...props} scene={scene} index={1} rightId="right" />);
    fireEvent.click(screen.getByRole("button", { name: "撤下修复" }));
    expect(choose).toHaveBeenLastCalledWith("scene", "right", null);
    view.unmount();
  } finally {
    pause.mockRestore();
    URL.createObjectURL = original;
    URL.revokeObjectURL = revoke;
  }
});
