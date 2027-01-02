import { useEffect, useRef, useState } from "react";
import { copyText } from "./director_workspace/clipboard";
import { useEscapeDismiss } from "./DismissibleDialog";

export type ExternalAgentTarget =
  | { kind: "project"; projectId: string }
  | { kind: "playground" };

export function ExternalAgentEntry({ target }: { target: ExternalAgentTarget }) {
  const [open, setOpen] = useState(false);
  const entry = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  useEscapeDismiss(entry, () => {
    setOpen(false);
    trigger.current?.focus();
  }, open);
  useEffect(() => {
    if (!open) return;
    function closeOutside(event: PointerEvent) {
      if (event.target instanceof Node && !entry.current?.contains(event.target)) setOpen(false);
    }
    document.addEventListener("pointerdown", closeOutside);
    return () => {
      document.removeEventListener("pointerdown", closeOutside);
    };
  }, [open]);
  return (
    <div className="external-agent-entry" ref={entry}>
      <button type="button" className="secondary-button" ref={trigger}
        aria-expanded={open} aria-controls="external-agent-panel"
        onClick={() => setOpen(!open)}>进入容器</button>
      {open ? <section id="external-agent-panel" className="external-agent-panel" aria-label="进入 Slatehand 容器">
        <ExternalAgentConnect target={target} />
      </section> : null}
    </div>
  );
}

function quote(value: string): string {
  return "'" + value.replaceAll("'", "'\\''") + "'";
}

export function ExternalAgentConnect({ target }: { target: ExternalAgentTarget }) {
  const [baseCommand, setCommand] = useState("");
  const [debug, setDebug] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState<boolean | null>(null);
  const projectId = target.kind === "project" ? target.projectId : null;
  const forPlayground = projectId === null;
  const command = baseCommand && debug ? `${baseCommand} --debug` : baseCommand;
  useEffect(() => {
    let cancelled = false;
    setCommand("");
    setError("");
    setCopied(null);
    void fetch("/api/local-connection").then(async (response) => {
      if (!response.ok) throw new Error("请用项目的 start.sh 启动 Slatehand，然后回到这里重试。");
      const value: unknown = await response.json();
      if (typeof value !== "object" || value === null ||
          !("command_prefix" in value) || typeof value.command_prefix !== "string" ||
          !("cwd" in value) || typeof value.cwd !== "string" ||
          Object.keys(value).length !== 2 ||
          (projectId !== null && !/^[0-9a-f]{32}$/.test(projectId))) {
        throw new Error("启动信息不完整，请刷新页面重试。");
      }
      const scope = projectId === null ? "--playground" : `--project ${quote(projectId)}`;
      if (!cancelled) setCommand(`cd ${quote(value.cwd)} && ${value.command_prefix} ${scope}`);
    }).catch((reason: unknown) => {
      if (!cancelled) setError(reason instanceof Error ? reason.message : "连接信息获取失败，请重试。");
    });
    return () => { cancelled = true; };
  }, [projectId]);
  return (
    <div className="external-agent-connect">
      <p>复制命令到本机终端，进入 {forPlayground ? "Playground" : "当前项目"} 的交互 Shell。首次运行需安装 Docker。</p>
      <p>在 Shell 中输入 <code>codex</code>、<code>claude</code>、<code>agy</code>、<code>kimi</code>、<code>grok</code>、<code>pi</code> 或 <code>dsh</code>。退出 Agent 后回到 Shell。</p>
      <label className="external-agent-debug">
        <input type="checkbox" checked={debug} onChange={(event) => {
          setDebug(event.target.checked);
          setCopied(null);
        }} />
        <span>调试模式：让 Agent 以第一优先级主动汇报 Core 的错误与不合理设计</span>
      </label>
      {error ? <p role="alert">{error}</p> : command ? <>
        <button type="button" onClick={async () => {
          try {
            setCopied(await copyText(command));
          } catch { setCopied(false); }
        }}>{copied ? "已复制启动命令" : "复制启动命令"}</button>
        <textarea aria-label="启动命令" readOnly rows={3} value={command}
          onFocus={(event) => event.currentTarget.select()} />
        <p role="status">{copied ? "已复制。请粘贴到本机终端运行。" : copied === false ? "未能自动复制，请选中上方命令手动复制。" : "也可以选中上方命令手动复制。"}</p>
      </> : <p>正在准备启动命令…</p>}
    </div>
  );
}
