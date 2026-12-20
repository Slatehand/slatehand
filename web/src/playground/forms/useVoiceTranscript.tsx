import { useRef, useState } from "react";
import type {
  ManifestRecipe,
  PlaygroundCapabilityInfo,
  PlaygroundRun,
} from "../../api";
import { playgroundApi } from "../api";
import {
  recipeDefaults,
  recipeParametersError,
  slotWireKey,
} from "./RecipeForm";

type Params = Record<string, unknown>;
type Target = {
  recipeId: string;
  voiceId?: string;
  audioKey: string;
  textKey: string;
  assetId: string;
};

function referenceKeys(recipe: ManifestRecipe) {
  if (recipe.capability !== "speech.synthesize") return;
  const audio = recipe.slots.find((slot) => slot.role === "voice_reference");
  const text = recipe.params.find((field) => field.role === "voice_transcript");
  if (audio && text) return { audioKey: slotWireKey(audio), textKey: text.key };
}

function hasText(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function knownTranscript(
  assetId: string,
  capabilities: PlaygroundCapabilityInfo[],
  runs: PlaygroundRun[],
) {
  const source = runs.find((run) => run.output_asset_id === assetId);
  const field = capabilities
    .find((item) => item.id === source?.capability)
    ?.recipe?.recipe.params.find((param) => param.role === "speech_text");
  const original = source && field && source.parameters[field.key];
  if (hasText(original)) return original;
  const previous = runs.find(
    (run) =>
      run.phase === "succeeded" &&
      run.input_asset_ids.length === 1 &&
      run.input_asset_ids[0] === assetId &&
      hasText(run.result?.transcript),
  );
  return previous?.result?.transcript;
}

export function useVoiceTranscript(
  capabilities: PlaygroundCapabilityInfo[],
  runs: PlaygroundRun[],
  onSubmitted: (run: PlaygroundRun) => void,
  patch: (
    recipeId: string,
    voiceId: string | undefined,
    fill: (params: Params) => Params,
  ) => void,
) {
  const asr = capabilities.find(
    (item) =>
      item.available && item.recipe?.recipe.capability === "speech.recognize",
  )?.recipe?.recipe;
  const input = asr?.slots.find((slot) => slot.role === "source_audio");
  const pending = useRef(new Map<string, Promise<PlaygroundRun>>());
  const activeTargets = useRef(new Map<string, Target>());
  const [states, setStates] = useState<
    Record<string, { assetId: string; error?: string } | undefined>
  >({});

  function asrParameters(assetId: string) {
    if (
      !asr ||
      !input ||
      input.maximum !== 1 ||
      input.describe !== "none" ||
      !input.media_types.includes("audio/wav")
    )
      return null;
    const params = { ...recipeDefaults(asr), [slotWireKey(input)]: assetId };
    return recipeParametersError(asr, params) ? null : params;
  }

  async function transcribe(target: Target) {
    const { recipeId, voiceId, assetId, audioKey, textKey } = target;
    const id = voiceId ?? recipeId;
    const params = asrParameters(assetId);
    if (!asr || !params) return;
    activeTargets.current.set(id, target);
    setStates((s) => ({ ...s, [id]: { assetId } }));
    const key = asr.id + ":" + assetId;
    try {
      let request = pending.current.get(key);
      if (!request) {
        request = playgroundApi
          .submitRun(asr.id, params, null)
          .then((run) => {
            onSubmitted(run);
            return run;
          })
          .finally(() => pending.current.delete(key));
        pending.current.set(key, request);
      }
      const run = await request;
      if (activeTargets.current.get(id) !== target) return;
      if (run.phase !== "succeeded") throw new Error(run.message);
      const value = run.result?.transcript;
      if (!hasText(value)) throw new Error("未识别到文字，请手填或重试。");
      patch(recipeId, voiceId, (latest) =>
        latest[audioKey] === assetId && !hasText(latest[textKey])
          ? { ...latest, [textKey]: value }
          : latest,
      );
      setStates((s) => ({ ...s, [id]: undefined }));
    } catch (caught) {
      if (activeTargets.current.get(id) !== target) return;
      const error =
        caught instanceof Error ? caught.message : "转写失败，请手填或重试。";
      setStates((s) => ({ ...s, [id]: { assetId, error } }));
    } finally {
      if (activeTargets.current.get(id) === target)
        activeTargets.current.delete(id);
    }
  }

  // 只在显式换参考时发起识别，轮询、重挂载或清空文字稿都不会重复提交。
  function change(
    recipe: ManifestRecipe,
    before: Params,
    next: Params,
    voiceId?: string,
  ) {
    const keys = referenceKeys(recipe);
    if (!keys) return next;
    const { audioKey, textKey } = keys;
    const assetId = next[audioKey];
    const id = voiceId ?? recipe.id;
    if (assetId === before[audioKey] && next[textKey] === before[textKey])
      return next;
    activeTargets.current.delete(id);
    setStates((s) => (s[id] ? { ...s, [id]: undefined } : s));
    if (
      assetId === before[audioKey] ||
      (!before[audioKey] && hasText(next[textKey]))
    )
      return next;
    if (typeof assetId !== "string") return { ...next, [textKey]: null };
    const known = knownTranscript(assetId, capabilities, runs);
    if (hasText(known)) return { ...next, [textKey]: known };
    void transcribe({ ...keys, recipeId: recipe.id, voiceId, assetId });
    return { ...next, [textKey]: null };
  }

  function control(
    recipe: ManifestRecipe,
    params: Params,
    disabled: boolean,
    voiceId?: string,
  ) {
    const keys = referenceKeys(recipe);
    if (!keys || !asr || !input || hasText(params[keys.textKey])) return null;
    const assetId = params[keys.audioKey];
    if (typeof assetId !== "string" || !asrParameters(assetId)) return null;
    const state = states[voiceId ?? recipe.id];
    const matching = state?.assetId === assetId ? state : undefined;
    if (matching && !matching.error)
      return (
        <p role="status" className="playground-hint">
          正在转写参考音频…
        </p>
      );
    return (
      <div>
        {matching?.error && (
          <p className="playground-warning" role="alert">
            {matching.error}
          </p>
        )}
        <button
          type="button"
          className="secondary-button"
          disabled={disabled}
          onClick={() =>
            void transcribe({ ...keys, recipeId: recipe.id, voiceId, assetId })
          }
        >
          {matching ? "重试转写" : "转写参考音频"}
        </button>
      </div>
    );
  }

  return { change, control };
}
