import type { DialogueAudio, StructuredDirectorSnapshot } from "../api";
import type { WorkspaceFlatProps } from "./contracts";
import { AudioPlayer } from "../AudioPlayer";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { useProtectedValue } from "./draft_protection";
import "./dialogue_mixer.css";

type Track = {
  id: string;
  name: string;
  start: number;
  duration: number;
  url?: string;
  controls: ReactNode;
};

export function DialogueMixer({
  tracks,
  busy,
  adopted,
  onApply,
  onGenerate,
}: {
  tracks: Track[];
  busy: boolean;
  adopted: boolean;
  onApply?: (starts: Record<string, number>) => void;
  onGenerate?: () => void;
}) {
  const draft = useProtectedValue(
    Object.fromEntries(tracks.map((t) => [t.id, String(t.start)])),
  );
  const context = useRef<AudioContext | null>(null);
  const [playing, setPlaying] = useState(false);
  const [error, setError] = useState("");
  const starts = Object.fromEntries(
    tracks.map(({ id }) => [
      id,
      draft.value[id]?.trim() ? Number(draft.value[id]) : NaN,
    ]),
  );
  const valid = Object.values(starts).every(
    (n) => Number.isFinite(n) && n >= 0,
  );
  const ready = valid && tracks.every((t) => t.url && t.duration > 0);
  const end = valid
    ? Math.max(...tracks.map((t) => starts[t.id] + t.duration))
    : 0;
  const changed = !adopted || tracks.some((t) => starts[t.id] !== t.start);
  const sources = JSON.stringify(
    tracks.map((t) => [t.id, t.url, starts[t.id]]),
  );

  function stop() {
    const current = context.current;
    context.current = null;
    if (current) void current.close();
    setPlaying(false);
  }
  useEffect(() => {
    setPlaying(false);
    return () => {
      if (context.current) void context.current.close();
      context.current = null;
    };
  }, [sources]);

  async function preview() {
    if (playing) return stop();
    setError("");
    if (typeof AudioContext === "undefined") {
      setError("当前浏览器不支持多轨试听。");
      return;
    }
    const audio = new AudioContext();
    context.current = audio;
    setPlaying(true);
    try {
      await audio.resume();
      const buffers = await Promise.all(
        tracks.map(async (t) => {
          const response = await fetch(t.url!);
          if (!response.ok) throw new Error();
          return audio.decodeAudioData(await response.arrayBuffer());
        }),
      );
      if (context.current !== audio) return;
      const gain = audio.createGain();
      gain.channelCount = 1;
      gain.channelCountMode = "explicit";
      gain.gain.value = 1 / tracks.length;
      gain.connect(audio.destination);
      // 所有轨道解码完成后共用同一时钟，网络延迟不参与排期。
      const zero = audio.currentTime + 0.05;
      let remaining = tracks.length;
      buffers.forEach((buffer, i) => {
        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.connect(gain);
        source.onended = () => {
          if (--remaining === 0 && context.current === audio) stop();
        };
        source.start(zero + starts[tracks[i].id]);
      });
    } catch {
      if (context.current === audio) {
        stop();
        setError("混合试听失败，请检查各轨音频。");
      }
    }
  }
  return (
    <section
      className="dialogue-card-section dialogue-mixer"
      aria-label="齐声配音"
    >
      <div className="mix-actions mix-header">
        <h4>齐声配音 · {tracks.length} 人</h4>
        <button
          type="button"
          disabled={busy || !onGenerate}
          onClick={onGenerate}
        >
          全部生成 TTS
        </button>
      </div>
      <p>组内起点相对这句对白计算，保留每个人的语速和停顿。</p>
      {tracks.map((t) => (
        <div className="mix-track" key={t.id}>
          <div className="mix-actions">
            <strong>{t.name}</strong>
            <label>
              组内起点
              <input
                type="number"
                aria-label={t.name + "组内起点（秒）"}
                min="0"
                step="0.01"
                disabled={busy}
                value={draft.value[t.id] ?? ""}
                onChange={(e) =>
                  draft.setValue({ ...draft.value, [t.id]: e.target.value })
                }
              />{" "}
              秒
            </label>
            <small>
              {t.duration ? t.duration.toFixed(3) + " 秒" : "待选音频"}
            </small>
          </div>
          <div className="mix-lane" aria-hidden="true">
            {end > 0 && t.duration > 0 && (
              <div
                style={{
                  left: (100 * starts[t.id]) / end + "%",
                  width: (100 * t.duration) / end + "%",
                }}
              />
            )}
          </div>
          {t.controls}
        </div>
      ))}
      <div className="mix-actions mix-footer">
        <button type="button" disabled={!ready} onClick={() => void preview()}>
          {playing ? "停止试听" : "混合试听"}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() =>
            draft.setValue(Object.fromEntries(tracks.map((t) => [t.id, "0"])))
          }
        >
          全部归零
        </button>
        {ready && <span>合计 {end.toFixed(3)} 秒</span>}
        <button
          className="primary-button"
          type="button"
          disabled={busy || !ready || !changed || !onApply || draft.conflict}
          onClick={() => {
            stop();
            draft.setValue(
              Object.fromEntries(
                tracks.map((t) => [t.id, String(starts[t.id])]),
              ),
            );
            onApply?.(starts);
          }}
        >
          合成并采用
        </button>
      </div>
      {!valid && <p role="alert">请为每个人填写非负的组内起点。</p>}
      {draft.conflict && (
        <p role="alert">
          组内起点已被其他操作修改。
          <button type="button" onClick={draft.reset}>
            重新加载起点
          </button>
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {changed && <p>待合成。采用新音频后，需要重新校准本段时序并选择视频。</p>}
    </section>
  );
}

export function ChorusDialogue({
  item,
  snapshot,
  character,
  busy,
  onGenerate,
  onSelect,
  renderActions,
  onPick,
  onMix,
}: {
  item: DialogueAudio;
  snapshot: StructuredDirectorSnapshot;
  character: (id: string) => string;
  busy: boolean;
  onGenerate?: WorkspaceFlatProps["onGenerateDialogue"];
  renderActions: (
    generation: StructuredDirectorSnapshot["generations"][number],
    selection?: ReactNode,
  ) => ReactNode;
  onSelect?: WorkspaceFlatProps["onSelectDialogueAudio"];
  onPick?: (id: string) => void;
  onMix?: WorkspaceFlatProps["onMixDialogue"];
}) {
  const assets = new Map(snapshot.assets.map((a) => [a.id, a]));
  const canSelectAudio = snapshot.allowed_actions.includes(
    "select_dialogue_audio",
  );
  const generating = snapshot.generations.some(
    (g) =>
      g.kind === "dialogue_audio" &&
      ["submitting", "queued", "running"].includes(g.phase) &&
      item.tracks?.some((t) => t.target_id === g.target_id),
  );
  return (
    <DialogueMixer
      busy={busy}
      adopted={!!item.mix_current}
      onGenerate={
        onGenerate &&
        !generating &&
        snapshot.allowed_actions.includes("generate_dialogue")
          ? () => onGenerate(item.dialogue_line_id)
          : undefined
      }
      onApply={
        canSelectAudio && onMix
          ? (starts) => onMix(item.dialogue_line_id, starts)
          : undefined
      }
      tracks={(item.tracks ?? []).map((t) => {
        const name = character(t.character_id);
        const source = t.selected_audio_asset_id
          ? assets.get(t.selected_audio_asset_id)
          : undefined;
        const history = snapshot.generations.filter(
          (g) =>
            g.kind === "dialogue_audio" &&
            g.target_id === t.target_id &&
            !g.dismissed,
        );
        const active = history.find((g) =>
          ["submitting", "queued", "running"].includes(g.phase),
        );
        const takes = history.filter(
          (g) => g.phase === "succeeded" && g.output_asset_id,
        );
        const latest = history.at(-1);
        return {
          id: t.target_id,
          name,
          start: t.offset_seconds,
          duration: source?.duration_seconds ?? 0,
          url: source?.content_url,
          controls: (
            <>
              {source && (
                <AudioPlayer
                  aria-label={"试听声部 " + name}
                  src={source.content_url}
                />
              )}
              <div className="mix-actions">
                <button
                  type="button"
                  disabled={
                    busy ||
                    !!active ||
                    !onGenerate ||
                    !snapshot.allowed_actions.includes("generate_dialogue")
                  }
                  onClick={() => onGenerate?.(t.target_id)}
                >
                  {active ? "生成中" : "生成 " + name}
                </button>
                <button
                  type="button"
                  disabled={busy || !canSelectAudio || !onPick}
                  onClick={() => onPick?.(t.target_id)}
                >
                  从资产库复用音频
                </button>
              </div>
              {latest &&
                ["failed", "submission_uncertain"].includes(latest.phase) && (
                  <div role="alert">
                    <p>{latest.message || "配音失败"}</p>
                    {renderActions(latest)}
                  </div>
                )}
              {takes.length > 0 && (
                <details open={!source}>
                  <summary>
                    {name} 的候选（{takes.length}）
                  </summary>
                  {takes.map((g) => {
                    const take = assets.get(g.output_asset_id!);
                    return (
                      take && (
                        <div key={g.id} className="dialogue-audio-candidate">
                          <AudioPlayer
                            aria-label={
                              "试听 " + name + " 候选 " + g.id.slice(0, 6)
                            }
                            src={take.content_url}
                          />
                          {renderActions(
                            g,
                            <button
                              type="button"
                              disabled={
                                busy ||
                                !onSelect ||
                                !g.allowed_actions.includes(
                                  "select_dialogue_audio",
                                ) ||
                                source?.id === take.id
                              }
                              onClick={() => onSelect?.(t.target_id, g.id)}
                            >
                              {source?.id === take.id
                                ? "当前已选"
                                : "选择候选 " + g.id.slice(0, 6)}
                            </button>,
                          )}
                          {g.inputs_outdated && (
                            <small className="dialogue-candidate-notice">生成后输入已变化</small>
                          )}
                        </div>
                      )
                    );
                  })}
                </details>
              )}
            </>
          ),
        };
      })}
    />
  );
}
