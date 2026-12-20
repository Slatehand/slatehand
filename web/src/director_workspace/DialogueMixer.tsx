import type { DialogueAudio, StructuredDirectorSnapshot } from "../api";
import type { WorkspaceFlatProps } from "./contracts";
import { AudioPlayer } from "../AudioPlayer";
import type { ReactNode } from "react";
import { VoiceMixer, type VoiceTrack } from "../VoiceMixer";
import { useProtectedValue } from "./draft_protection";
import "./dialogue_mixer.css";

export function DialogueMixer({
  tracks,
  busy,
  adopted,
  onApply,
  onGenerate,
}: {
  tracks: (VoiceTrack & { start: number })[];
  busy: boolean;
  adopted: boolean;
  onApply?: (starts: Record<string, number>) => void;
  onGenerate?: () => void;
}) {
  const draft = useProtectedValue(
    Object.fromEntries(tracks.map((t) => [t.id, String(t.start)])),
  );
  const changed =
    !adopted || tracks.some((t) => Number(draft.value[t.id]) !== t.start);
  return (
    <div className="dialogue-card-section">
      <VoiceMixer
        tracks={tracks}
        busy={busy}
        values={draft.value}
        onChange={draft.setValue}
        actions={
          <button
            type="button"
            disabled={busy || !onGenerate}
            onClick={onGenerate}
          >
            全部生成 TTS
          </button>
        }
        applyLabel="合成并采用"
        onApply={
          changed && !draft.conflict && onApply
            ? (starts) => {
                draft.setValue(
                  Object.fromEntries(
                    tracks.map((t) => [t.id, String(starts[t.id])]),
                  ),
                );
                onApply(starts);
              }
            : undefined
        }
      >
        {draft.conflict && (
          <p role="alert">
            组内起点已被其他操作修改。
            <button type="button" onClick={draft.reset}>
              重新加载起点
            </button>
          </p>
        )}
        {changed && (
          <p>待合成。采用新音频后，需要重新校准本段时序并选择视频。</p>
        )}
      </VoiceMixer>
    </div>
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
