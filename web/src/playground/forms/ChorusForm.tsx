import { useState, type Dispatch, type SetStateAction } from "react";

import type { PlaygroundCapabilityInfo, PlaygroundRun } from "../../api";
import { AudioPlayer } from "../../AudioPlayer";
import { VoiceMixer } from "../../VoiceMixer";
import type { useVoiceTranscript } from "./useVoiceTranscript";
import { playgroundApi } from "../api";
import { AssetSlot, TextField, useFormContext } from "./common";
import {
  RecipeForm,
  completeRecipeParameters,
  recipeDefaults,
  recipeParametersError,
  slotWireKey,
} from "./RecipeForm";

import {
  chorusRecipe,
  newVoice,
  type ChorusDraft,
  type Voice,
} from "./chorusDraft";

export function ChorusForm({
  draft,
  setDraft,
  capabilities,
  runs,
  transcripts,
  onSubmitted,
  setSubmitting,
}: {
  draft: ChorusDraft;
  setDraft: Dispatch<SetStateAction<ChorusDraft>>;
  capabilities: PlaygroundCapabilityInfo[];
  runs: PlaygroundRun[];
  transcripts: ReturnType<typeof useVoiceTranscript>;
  onSubmitted: (run: PlaygroundRun) => void;
  setSubmitting: (busy: boolean) => void;
}) {
  const { assets, disabled } = useFormContext();
  const [error, setError] = useState("");
  // 提交回执先于下一轮快照到达，刷新后只凭 runId 查当前结果。
  const [receipts, setReceipts] = useState<Record<string, PlaygroundRun>>({});
  const recipe = chorusRecipe(capabilities);
  const text = recipe?.params.find((field) => field.role === "speech_text");
  const reference = recipe?.slots.find(
    (slot) => slot.role === "voice_reference",
  );
  const canClone = recipe && text && reference;
  const { voices } = draft;

  function update(id: string, patch: Partial<Voice>) {
    setError("");
    setDraft((current) => ({
      ...current,
      voices: current.voices.map((v) => (v.id === id ? { ...v, ...patch } : v)),
    }));
  }

  const rows = voices.map((v, index) => {
    const direct = v.direct !== undefined || !canClone;
    const params: Record<string, unknown> =
      recipe && text
        ? {
            ...recipeDefaults(recipe),
            ...(v.recipeId === recipe.id ? v.params : {}),
            [text.key]: draft.text,
          }
        : {};
    const run =
      v.runId && v.recipeId === recipe?.id
        ? (runs.find((r) => r.id === v.runId) ??
          (receipts[v.id]?.id === v.runId ? receipts[v.id] : undefined))
        : undefined;
    const active =
      !!run && ["submitting", "queued", "running"].includes(run.phase);
    const output = direct ? v.direct : run?.output_asset_id;
    const asset = assets.find((a) => a.id === output);
    const voiceId = reference && params[slotWireKey(reference)];
    const sample = assets.find((a) => a.id === voiceId);
    const validation =
      !direct && recipe
        ? (recipeParametersError(recipe, params) ??
          (sample ? null : "请重新选择参考音频。"))
        : null;
    return {
      v,
      name: "声部 " + (index + 1),
      params,
      run,
      active,
      direct,
      asset,
      sample,
      validation,
    };
  });
  const included = rows.filter((row) => row.v.included);
  const cloneRows = included.filter((row) => !row.direct);

  async function submit(targets: typeof rows, starts?: Record<string, number>) {
    setSubmitting(true);
    setError("");
    let last: PlaygroundRun | undefined;
    let current = "";
    try {
      if (starts) {
        last = await playgroundApi.submitRun(
          "audio.chorus",
          {
            tracks: targets.map(({ v, asset }) => ({
              asset_id: asset!.id,
              start_seconds: starts[v.id],
            })),
          },
          null,
        );
      } else if (recipe) {
        for (const { v, name, params } of targets) {
          current = name;
          last = await playgroundApi.submitRun(
            recipe.id,
            completeRecipeParameters(recipe, params),
            name,
          );
          const receipt = last;
          setReceipts((current) => ({ ...current, [v.id]: receipt }));
          update(v.id, { runId: receipt.id });
        }
      }
    } catch (caught) {
      const message =
        caught instanceof Error ? caught.message : "提交失败，请重试。";
      setError(current ? current + "提交失败。" + message : message);
    } finally {
      setSubmitting(false);
      if (last) onSubmitted(last);
    }
  }

  return (
    <div className="playground-form playground-chorus">
      {error && (
        <p role="alert" className="playground-error">
          {error}
        </p>
      )}
      {canClone && rows.some((row) => !row.direct) ? (
        <>
          <TextField
            label="共同朗读文本"
            wireKey={text.key}
            multiline
            value={draft.text}
            disabled={disabled || rows.some((row) => row.active)}
            onChange={(value) =>
              setDraft({
                text: value,
                voices: voices.map((v) => ({ ...v, runId: undefined })),
              })
            }
          />
          <span className="playground-hint">
            {recipe.label} ·
            每人选一段参考音频，表演指示只描述单人。生成后可单独试听、调整起点，再合成一条
            WAV。
          </span>
        </>
      ) : (
        <span className="playground-hint">
          {canClone
            ? "当前使用已有干声，可直接调整起点并合成。"
            : "当前未配置声音克隆，可直接选用已录制的人声。"}
        </span>
      )}
      <VoiceMixer
        busy={disabled}
        values={Object.fromEntries(voices.map((v) => [v.id, v.start]))}
        onChange={(starts) =>
          setDraft({
            ...draft,
            voices: voices.map((v) => ({ ...v, start: starts[v.id] })),
          })
        }
        actions={
          <>
            <button
              type="button"
              disabled={disabled}
              onClick={() =>
                setDraft({ ...draft, voices: [...voices, newVoice()] })
              }
            >
              添加声部
            </button>
            {cloneRows.length > 0 && (
              <button
                type="button"
                className="primary-button"
                disabled={
                  disabled ||
                  cloneRows.some((row) => row.active || row.validation)
                }
                onClick={() => void submit(cloneRows)}
              >
                全部生成 TTS
              </button>
            )}
          </>
        }
        tracks={rows.map((row) => {
          const {
            v,
            name,
            params,
            asset,
            direct,
            active,
            run,
            validation,
            sample,
          } = row;
          return {
            id: v.id,
            included: v.included,
            name,
            duration: asset?.duration_seconds ?? 0,
            url: asset?.content_url,
            controls: (
              <div className="chorus-voice" role="group" aria-label={name}>
                {direct || !recipe || !reference ? (
                  <AssetSlot
                    label="已有干声"
                    kind="audio"
                    wireKey="asset_id"
                    assetId={v.direct ?? null}
                    disabled={disabled}
                    onChange={(direct) => update(v.id, { direct })}
                  />
                ) : (
                  <>
                    <RecipeForm
                      recipe={{ ...recipe, params: [] }}
                      values={params}
                      disabled={disabled || active}
                      onChange={(values) => {
                        update(v.id, {
                          params: transcripts.change(
                            recipe,
                            params,
                            values,
                            v.id,
                          ),
                          recipeId: recipe.id,
                          runId: undefined,
                        });
                      }}
                    />
                    {sample && (
                      <AudioPlayer
                        aria-label={name + "参考音频"}
                        src={sample.content_url}
                      />
                    )}
                    <RecipeForm
                      draftKey={recipe.id + "." + v.id}
                      transcriptControl={
                        sample &&
                        transcripts.control(
                          recipe,
                          params,
                          disabled || active,
                          v.id,
                        )
                      }
                      recipe={{
                        ...recipe,
                        slots: [],
                        params: recipe.params
                          .filter((p) => p.role !== "speech_text")
                          .map((p) => ({
                            ...p,
                            advanced: p.role !== "voice_transcript",
                          })),
                      }}
                      values={params}
                      disabled={disabled || active}
                      onChange={(values) =>
                        update(v.id, {
                          params: transcripts.change(
                            recipe,
                            params,
                            values,
                            v.id,
                          ),
                          recipeId: recipe.id,
                          runId: undefined,
                        })
                      }
                    />
                  </>
                )}
                {asset && (
                  <div className="chorus-take">
                    <strong>{direct ? "已选干声" : "生成结果"}</strong>
                    <AudioPlayer
                      aria-label={"试听" + name}
                      src={asset.content_url}
                    />
                  </div>
                )}
                {!direct && run && !asset && (
                  <p role="status">
                    {run.phase === "succeeded"
                      ? "生成音频已删除，请重新生成。"
                      : run.message}
                  </p>
                )}
                {validation && draft.text.trim() && <small>{validation}</small>}
                <div className="mix-actions">
                  {!direct && (
                    <button
                      type="button"
                      disabled={disabled || active || !!validation}
                      onClick={() => void submit([row])}
                    >
                      {active ? "生成中" : (asset ? "重新生成" : "生成") + name}
                    </button>
                  )}
                  {canClone && (
                    <button
                      type="button"
                      disabled={disabled || active}
                      onClick={() =>
                        update(v.id, { direct: direct ? undefined : null })
                      }
                    >
                      {direct ? "使用参考音频" : "改用已有干声"}
                    </button>
                  )}
                  {voices.length > 2 && (
                    <button
                      type="button"
                      disabled={disabled || active}
                      onClick={() =>
                        setDraft({
                          ...draft,
                          voices: voices.filter((x) => x.id !== v.id),
                        })
                      }
                    >
                      移除{name}
                    </button>
                  )}
                </div>
              </div>
            ),
          };
        })}
        applyLabel="合成 WAV"
        onInclude={(id, included) => update(id, { included })}
        onApply={(starts) => void submit(included, starts)}
      />
    </div>
  );
}
