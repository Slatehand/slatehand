import "./chorus.css";
import { useRef, useState, type Dispatch, type SetStateAction } from "react";

import type { PlaygroundCapabilityInfo, PlaygroundRun } from "../../api";
import { AudioPlayer } from "../../AudioPlayer";
import { VoiceMixer } from "../../VoiceMixer";
import type { useVoiceTranscript } from "./useVoiceTranscript";
import { playgroundApi } from "../api";
import { useFormContext } from "./common";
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
  const { assets, disabled, requestAsset } = useFormContext();
  const [error, setError] = useState("");
  const addedVoice = useRef<string | null>(null);
  // 提交回执先于下一轮快照到达，刷新后只凭 runId 查当前结果。
  const [receipts, setReceipts] = useState<Record<string, PlaygroundRun>>({});
  const recipe = chorusRecipe(capabilities);
  const text = recipe?.params.find((field) => field.role === "speech_text");
  const reference = recipe?.slots.find(
    (slot) => slot.role === "voice_reference",
  );
  const transcriptField = recipe?.params.find(
    (p) => p.role === "voice_transcript",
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
    const params = recipe
      ? {
          ...recipeDefaults(recipe),
          ...(v.recipeId === recipe.id ? v.params : {}),
        }
      : {};
    const synthesis = text ? { ...params, [text.key]: v.text } : params;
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
        ? (recipeParametersError(recipe, synthesis) ??
          (sample ? null : "请重新选择参考音频。"))
        : null;
    return {
      v,
      name: "声部 " + (index + 1),
      params,
      synthesis,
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
        for (const { v, name, synthesis } of targets) {
          current = name;
          last = await playgroundApi.submitRun(
            recipe.id,
            completeRecipeParameters(recipe, synthesis),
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
      {!canClone && (
        <p className="playground-hint">未配置声音克隆，可以使用已有干声。</p>
      )}
      <VoiceMixer
        mode="timeline"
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
              onClick={() => {
                const voice = newVoice();
                addedVoice.current = voice.id;
                setDraft({ voices: [...voices, voice] });
              }}
            >
              <span aria-hidden="true">＋ </span>添加声部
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
          const source = direct ? asset : sample;
          const sourceId = direct
            ? v.direct
            : reference && params[slotWireKey(reference)];
          const sourceLabel = direct
            ? "已有干声"
            : (reference?.label ?? "参考音色");
          const locked = disabled || active;
          const showReference =
            v.showReference ??
            (!!transcriptField &&
              !String(params[transcriptField.key] ?? "").trim());
          const changeParameters = (values: Record<string, unknown>) => {
            if (!recipe) return;
            update(v.id, {
              showReference:
                reference &&
                values[slotWireKey(reference)] !==
                  params[slotWireKey(reference)]
                  ? undefined
                  : showReference,
              params: transcripts.change(recipe, params, values, v.id),
              recipeId: recipe.id,
              runId: undefined,
            });
          };
          const selectSource = (id: string | null) => {
            if (direct) update(v.id, { direct: id });
            else if (reference)
              changeParameters({ ...params, [slotWireKey(reference)]: id });
          };
          const transcript =
            !direct &&
            sample &&
            recipe &&
            transcripts.control(recipe, params, locked, v.id);
          return {
            id: v.id,
            collapsed: v.collapsed,
            onToggle: () => update(v.id, { collapsed: !v.collapsed }),
            summary: direct ? (asset?.display_name ?? "未选择干声") : v.text,
            headerAction: voices.length > 2 && (
              <button
                type="button"
                className="chorus-remove"
                aria-label={"移除" + name}
                title={"移除" + name}
                disabled={locked}
                onClick={() =>
                  setDraft({ voices: voices.filter((x) => x.id !== v.id) })
                }
              >
                <svg
                  width="16"
                  height="16"
                  viewBox="0 0 20 20"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.55"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M3 5h14M8 5V3h4v2M5 5l1 12h8l1-12M8.5 8v6m3-6v6" />
                </svg>
              </button>
            ),
            included: v.included,
            name,
            duration: asset?.duration_seconds ?? 0,
            url: asset?.content_url,
            controls: (
              <div
                className="chorus-voice"
                role="group"
                aria-label={name}
                ref={(node) => {
                  if (!node || addedVoice.current !== v.id) return;
                  addedVoice.current = null;
                  node
                    .querySelector<HTMLElement>("textarea, .chorus-pick")
                    ?.focus();
                }}
              >
                {!direct && (
                  <textarea
                    className="chorus-line"
                    aria-label={name + " 台词"}
                    placeholder="输入这个声部的台词…"
                    rows={2}
                    value={v.text}
                    disabled={locked}
                    onChange={(e) =>
                      update(v.id, { text: e.target.value, runId: undefined })
                    }
                  />
                )}
                <div className="chorus-source">
                  <button
                    type="button"
                    className="chorus-pick"
                    disabled={locked}
                    title={
                      source
                        ? "更换" + sourceLabel + " · " + source.display_name
                        : undefined
                    }
                    aria-label={`从资产选择（${sourceLabel}）`}
                    onClick={() =>
                      requestAsset({
                        mediaKind: "audio",
                        mediaTypes: direct ? undefined : reference?.media_types,
                        durationSeconds: direct
                          ? undefined
                          : reference?.duration_seconds,
                        onPick: selectSource,
                      })
                    }
                  >
                    <svg
                      width="16"
                      height="16"
                      viewBox="0 0 20 20"
                      fill="none"
                      stroke="currentColor"
                      strokeWidth="1.8"
                      strokeLinecap="round"
                      aria-hidden="true"
                    >
                      <path d="M2 8v4m4-7v10m4-13v16m4-12v8m4-6v4" />
                    </svg>
                    <span>
                      {source?.display_name ??
                        (sourceId
                          ? "素材已删除，请重新选择"
                          : "选择" + sourceLabel)}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="chorus-clear"
                    title={"清除" + sourceLabel}
                    aria-label={`清除（${sourceLabel}）`}
                    hidden={!sourceId}
                    disabled={locked || !sourceId}
                    onClick={() => selectSource(null)}
                  >
                    ×
                  </button>
                  {!direct && sample && (
                    <button
                      type="button"
                      aria-expanded={showReference}
                      onClick={() =>
                        update(v.id, { showReference: !showReference })
                      }
                    >
                      {showReference
                        ? "收起参考"
                        : transcriptField
                          ? "样音与原文"
                          : "试听样音"}
                    </button>
                  )}
                  {canClone && (
                    <button
                      type="button"
                      className="chorus-mode"
                      disabled={locked}
                      onClick={() =>
                        update(v.id, { direct: direct ? undefined : null })
                      }
                    >
                      {direct ? "使用参考音频" : "改用已有干声"}
                    </button>
                  )}
                </div>
                {!direct && recipe && (
                  <>
                    {!showReference && transcript}
                    <div
                      className="chorus-reference"
                      hidden={!sample || !showReference}
                    >
                      {sample && (
                        <AudioPlayer
                          aria-label={name + "参考音频"}
                          src={sample.content_url}
                        />
                      )}
                      <RecipeForm
                        transcriptControl={showReference && transcript}
                        recipe={{
                          ...recipe,
                          slots: [],
                          params: transcriptField ? [transcriptField] : [],
                        }}
                        values={params}
                        disabled={locked}
                        onChange={changeParameters}
                      />
                    </div>
                    <RecipeForm
                      recipe={{
                        ...recipe,
                        slots: recipe.slots.filter((s) => s !== reference),
                        params: recipe.params.filter(
                          (p) =>
                            p.role !== "speech_text" &&
                            p.role !== "voice_transcript",
                        ),
                      }}
                      values={params}
                      disabled={locked}
                      onChange={changeParameters}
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
                {validation && v.text.trim() && sample && (
                  <small>{validation}</small>
                )}
                {!direct && (
                  <button
                    type="button"
                    className="chorus-generate"
                    disabled={locked || !!validation}
                    onClick={() => void submit([row])}
                  >
                    {active ? "生成中" : (asset ? "重新生成" : "生成") + name}
                  </button>
                )}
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
