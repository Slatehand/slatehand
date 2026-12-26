import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { it, expect, vi } from "vitest";
import type { Scene } from "../api";
import { SceneSeamRepair } from "./SceneSeamRepair";
import { StoryNavigation } from "./StoryNavigation";
import type { WorkspaceFlatProps } from "./contracts";
import fixture from "../test/story_reader_fixture.json";

it("lets the director preview and adopt a repair separately from generating it", async () => {
  const id = "seam-candidate";
  const scene = structuredClone(fixture.continuity.production_snapshot.director_script.scenes[1]) as Scene;
  const rightId = scene.segments[2].id;
  scene.seam_repairs = [{
    right_segment_id: rightId, source_asset_ids: ["left-video", "right-video"],
    generation_ids: [id], selected_generation_id: null,
    outdated: false, can_generate: true, insufficient_context: false, seam_blend: true,
  }];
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
    const navigate = vi.fn();
    const nav = () => (
      <StoryNavigation title="潮汐" scenes={[scene]} target={null} timingConfirmed onChoose={navigate}
        renderSeamRepair={(item, rightId, index) => <SceneSeamRepair {...props} scene={item} rightId={rightId} index={index} />}>
        <p>正文</p>
      </StoryNavigation>
    );
    const view = render(nav());
    const list = within(screen.getByRole("list", { name: "场景 1 的生成片段" }));
    const entry = list.getByRole("button", { name: "修复接缝 · 片段 2 → 3" });
    const buttons = list.getAllByRole("button");
    expect(buttons[1]).toHaveTextContent("片段 2");
    expect(buttons[2]).toBe(entry);
    expect(buttons[3]).toHaveTextContent("片段 3");
    fireEvent.click(entry);
    expect(navigate).not.toHaveBeenCalled();
    expect(list.queryByRole("dialog")).toBeNull();
    const adopt = screen.getByRole("button", { name: "用于 Scene 成片" });
    await waitFor(() => expect(adopt).toBeEnabled());
    expect(preview).toHaveBeenCalledWith(scene.id, rightId, null, expect.any(AbortSignal));
    expect(preview).toHaveBeenCalledWith(scene.id, rightId, id, expect.any(AbortSignal));
    expect(choose).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "再生成一版" }));
    expect(generate).toHaveBeenCalledWith(scene.id, rightId);
    fireEvent.click(adopt);
    expect(choose).toHaveBeenCalledWith(scene.id, rightId, id);
    scene.seam_repairs[0].selected_generation_id = id;
    view.rerender(nav());
    fireEvent.click(screen.getByRole("button", { name: "撤下修复" }));
    expect(choose).toHaveBeenLastCalledWith(scene.id, rightId, null);
    view.unmount();
  } finally {
    pause.mockRestore();
    URL.createObjectURL = original;
    URL.revokeObjectURL = revoke;
  }
});
