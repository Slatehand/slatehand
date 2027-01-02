import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ExternalAgentConnect } from "./ExternalAgentConnect";
import { copyText } from "./director_workspace/clipboard";
vi.mock("./director_workspace/clipboard", () => ({ copyText: vi.fn() }));
afterEach(() => { vi.unstubAllGlobals(); vi.clearAllMocks(); });
it("generates a project-scoped Shell command without an Agent selection", async () => {
  const fetcher = vi.fn().mockResolvedValue({ ok: true, json: async () => ({ command_prefix: "'/opt/Python Env/python' -m integrations.agent_launcher --socket '/private/control.sock' --core-port 8765", cwd: "/some/Slatehand user's" }) });
  vi.stubGlobal("fetch", fetcher);
  vi.mocked(copyText).mockResolvedValue(true);
  render(<ExternalAgentConnect target={{ kind: "project", projectId: "a".repeat(32) }} />);
  expect(fetcher).toHaveBeenCalledWith("/api/local-connection");
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
  const text = await screen.findByRole("textbox", { name: "启动命令" });
  expect((text as HTMLTextAreaElement).value).not.toContain("--agent");
  expect((text as HTMLTextAreaElement).value).not.toMatch(/--model|--provider|--non-interactive/);
  expect((text as HTMLTextAreaElement).value).toContain("--project '" + "a".repeat(32) + "'");
  expect((text as HTMLTextAreaElement).value).toContain("user'\\''s'");
  fireEvent.click(screen.getByRole("button", { name: "复制启动命令" }));
  await screen.findByRole("button", { name: "已复制启动命令" });
  expect(copyText).toHaveBeenCalledWith((text as HTMLTextAreaElement).value);
});
it("does not fabricate a command for unavailable deployment", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: false }));
  render(<ExternalAgentConnect target={{ kind: "project", projectId: "a".repeat(32) }} />);
  await screen.findByRole("alert");
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "复制启动命令" })).not.toBeInTheDocument();
});

it("keeps the full selectable command when clipboard permission is unavailable", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ command_prefix: "python -m integrations.agent_launcher", cwd: "/Slatehand" }) }));
  vi.mocked(copyText).mockResolvedValue(false);
  render(<ExternalAgentConnect target={{ kind: "project", projectId: "b".repeat(32) }} />);
  fireEvent.click(await screen.findByRole("button", { name: "复制启动命令" }));
  await screen.findByText("未能自动复制，请选中上方命令手动复制。");
  expect(screen.getByRole("textbox", { name: "启动命令" })).toHaveAttribute("readonly");
});

it("generates a playground-scoped runnable command without --project", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ command_prefix: "python -m integrations.agent_launcher --socket '/private/control.sock' --core-port 8765", cwd: "/Slatehand" }) }));
  vi.mocked(copyText).mockResolvedValue(true);
  render(<ExternalAgentConnect target={{ kind: "playground" }} />);
  const text = await screen.findByRole("textbox", { name: "启动命令" });
  expect((text as HTMLTextAreaElement).value).toMatch(/--playground$/);
  expect((text as HTMLTextAreaElement).value).not.toContain("--project");
  expect((text as HTMLTextAreaElement).value).not.toContain("--agent");
});

it("appends --debug only when debug mode is checked", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue({ ok: true, json: async () => ({ command_prefix: "python -m integrations.agent_launcher", cwd: "/Slatehand" }) }));
  render(<ExternalAgentConnect target={{ kind: "project", projectId: "c".repeat(32) }} />);
  const text = await screen.findByRole("textbox", { name: "启动命令" });
  expect((text as HTMLTextAreaElement).value).not.toContain("--debug");
  fireEvent.click(screen.getByRole("checkbox", { name: /调试模式/ }));
  expect((text as HTMLTextAreaElement).value).toMatch(/--project 'c{32}' --debug$/);
  fireEvent.click(screen.getByRole("checkbox", { name: /调试模式/ }));
  expect((text as HTMLTextAreaElement).value).not.toContain("--debug");
});
