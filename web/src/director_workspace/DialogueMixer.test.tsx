import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { DialogueMixer } from "./DialogueMixer";

const tracks = ["小明", "小红", "小刚", "小青"].map((name, i) => ({
  id: String(i),
  name,
  duration: 1,
  url: "/wav/" + i,
  start: 0,
  controls: null,
}));
afterEach(() => vi.unstubAllGlobals());

it("起点只用于组内试听，采用时提交所有人，支持四人和全部归零", async () => {
  const onApply = vi.fn();
  const start = vi.fn();
  const close = vi.fn();
  vi.stubGlobal(
    "AudioContext",
    class {
      currentTime = 1;
      close = close;
      resume() {}
      decodeAudioData() {
        return {};
      }
      createGain() {
        return { gain: {}, connect: vi.fn() };
      }
      createBufferSource() {
        return { connect: vi.fn(), start };
      }
    },
  );
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      arrayBuffer: async () => new ArrayBuffer(1),
    })),
  );
  render(
    <DialogueMixer tracks={tracks} adopted busy={false} onApply={onApply} />,
  );
  const apply = screen.getByText("合成并采用");
  expect(apply).toBeDisabled();
  const offset = screen.getByLabelText("小红组内起点（秒）");
  fireEvent.change(offset, { target: { value: "-1" } });
  expect(apply).toBeDisabled();
  fireEvent.change(offset, { target: { value: "0.15" } });
  expect(screen.getByText("合计 1.150 秒")).toBeInTheDocument();
  fireEvent.click(screen.getByText("混合试听"));
  await waitFor(() => expect(start).toHaveBeenCalledTimes(4));
  expect(start.mock.calls.map((c) => c[0])).toEqual([1.05, 1.2, 1.05, 1.05]);
  expect(onApply).not.toHaveBeenCalled();
  fireEvent.click(apply);
  expect(close).toHaveBeenCalled();
  expect(onApply).toHaveBeenCalledWith({ "0": 0, "1": 0.15, "2": 0, "3": 0 });
  fireEvent.click(screen.getByText("全部归零"));
  expect(offset).toHaveValue(0);
});
