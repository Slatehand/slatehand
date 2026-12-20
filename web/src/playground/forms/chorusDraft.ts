import type { PlaygroundCapabilityInfo } from "../../api";
import { isRecord } from "../../api/validation";
import type { useVoiceTranscript } from "./useVoiceTranscript";
import { slotWireKey } from "./RecipeForm";

export type Voice = {
  id: string;
  start: string;
  text: string;
  // undefined 表示按参考音频克隆，null 表示正在选择已有干声。
  direct?: string | null;
  recipeId?: string;
  params: Record<string, unknown>;
  included: boolean;
  collapsed?: boolean;
  showReference?: boolean;
  runId?: string;
};

export type ChorusDraft = { voices: Voice[] };

// 旧标签页把台词存在顶层，声部参数中的文本可能早于最后一次编辑。
export function restoreChorus(value: unknown) {
  if (
    !isRecord(value) ||
    typeof value.text !== "string" ||
    !Array.isArray(value.voices)
  )
    return value;
  return {
    voices: value.voices.map((v) =>
      isRecord(v) ? { ...v, text: value.text } : v,
    ),
  };
}

export function isChorusDraft(value: unknown): boolean {
  return (
    isRecord(value) &&
    Array.isArray(value.voices) &&
    value.voices.length >= 2 &&
    value.voices.every(
      (v) =>
        isRecord(v) &&
        typeof v.id === "string" &&
        typeof v.start === "string" &&
        typeof v.text === "string" &&
        typeof v.included === "boolean" &&
        (v.collapsed === undefined || typeof v.collapsed === "boolean") &&
        (v.showReference === undefined ||
          typeof v.showReference === "boolean") &&
        (v.direct == null || typeof v.direct === "string") &&
        (v.runId === undefined || typeof v.runId === "string") &&
        (v.recipeId === undefined || typeof v.recipeId === "string") &&
        isRecord(v.params),
    ) &&
    new Set(value.voices.map((v) => v.id)).size === value.voices.length
  );
}

export function newVoice(): Voice {
  return {
    id: crypto.randomUUID(),
    start: "0",
    text: "",
    params: {},
    included: true,
  };
}

export function newChorus(): ChorusDraft {
  return { voices: [newVoice(), newVoice()] };
}

export function prefillChorus(
  parameters: Record<string, unknown>,
  known: Set<string>,
) {
  const draft = newChorus();
  if (Array.isArray(parameters.tracks) && parameters.tracks.length >= 2) {
    draft.voices = parameters.tracks.map(({ asset_id, start_seconds }) => ({
      ...newVoice(),
      start: String(start_seconds),
      direct: known.has(asset_id) ? asset_id : null,
    }));
  }
  return draft;
}

export function chorusRecipe(capabilities: PlaygroundCapabilityInfo[]) {
  return capabilities.find(
    (item) =>
      item.available && item.recipe?.recipe.capability === "speech.synthesize",
  )?.recipe?.recipe;
}

export function addReference(
  draft: ChorusDraft,
  assetId: string,
  capabilities: PlaygroundCapabilityInfo[],
  transcripts: ReturnType<typeof useVoiceTranscript>,
): ChorusDraft {
  const recipe = chorusRecipe(capabilities);
  const reference = recipe?.slots.find(
    (slot) => slot.role === "voice_reference",
  );
  if (!recipe || !reference) return draft;
  const key = slotWireKey(reference);
  const voices = [...draft.voices];
  const index = voices.findIndex(
    (v) =>
      v.included &&
      v.direct === undefined &&
      (v.recipeId !== recipe.id || !v.params[key]),
  );
  const voice = index < 0 ? newVoice() : voices[index];
  const before = voice.recipeId === recipe.id ? voice.params : {};
  const params = transcripts.change(
    recipe,
    before,
    { ...before, [key]: assetId },
    voice.id,
  );
  voices[index < 0 ? voices.length : index] = {
    ...voice,
    collapsed: false,
    recipeId: recipe.id,
    params,
    runId: undefined,
  };
  return { ...draft, voices };
}
