import { usePlaygroundState } from "./usePlaygroundState";
import { useEffect, useImperativeHandle, useState, type Ref } from "react";

import {
  SlatehandApiError,
  type PlaygroundAsset,
  type PlaygroundCapabilityId,
  type PlaygroundCapabilityInfo,
  type PlaygroundRun,
  type ManifestRecipe,
  type PlaygroundRecipePreview,
} from "../api";
import { isRecord } from "../api/validation";
import { playgroundApi } from "./api";
import {
  FormProvider,
  asDescribedAssets,
  asMaybeIdList,
  type AssetPickRequest,
  type SlotTarget,
} from "./forms/common";
import {
  RecipeForm,
  recipeDefaults,
  completeRecipeParameters,
  recipeParametersError,
  slotWireKey,
} from "./forms/RecipeForm";
import { useVoiceTranscript } from "./forms/useVoiceTranscript";
import { ChorusForm } from "./forms/ChorusForm";
import {
  addReference,
  isChorusDraft,
  newChorus,
  restoreChorus,
  prefillChorus,
} from "./forms/chorusDraft";
import { CAPABILITY_FORMS } from "./forms/index";
import {
  batchVariants,
  completeParameters,
  defaultParameters,
  parametersError,
} from "./forms/parameters";

export type RunFormHandle = {
  prefill: (
    capability: PlaygroundCapabilityId,
    parameters: Record<string, unknown>,
  ) => void;
  fillSlot: (target: SlotTarget, assetId: string) => void;
};

// 01 §12.8 与风险 R7 的统一文案。
export const DELETED_INPUT_NOTICE = "部分输入素材已删除，已清空对应槽位";
const QUEUE_NOTICE =
  "提交后进入对应模型服务的队列，与项目生产任务按提交顺序排队。";

function stripMissingAssets(
  capability: PlaygroundCapabilityId,
  parameters: Record<string, unknown>,
  known: Set<string>,
  recipe?: ManifestRecipe,
): { parameters: Record<string, unknown>; removed: boolean } {
  const result = recipe
    ? recipeDefaults(recipe)
    : defaultParameters(capability);
  for (const key of Object.keys(result)) {
    if (Object.hasOwn(parameters, key)) result[key] = parameters[key];
  }
  let removed = false;
  for (const key of Object.keys(result)) {
    if (!key.endsWith("_asset_id")) continue;
    const value = result[key];
    if (typeof value === "string" && value.length > 0 && !known.has(value)) {
      result[key] = null;
      const voice = recipe?.slots.find(
        (slot) => slot.role === "voice_reference",
      );
      const transcript = recipe?.params.find(
        (field) => field.role === "voice_transcript",
      );
      if (voice && transcript && key === slotWireKey(voice))
        result[transcript.key] = null;
      removed = true;
    }
  }
  for (const key of Object.keys(result)) {
    if (key.endsWith("_asset_ids") && Array.isArray(result[key])) {
      const items = asMaybeIdList(result[key]);
      const kept = items.filter((item) => item === null || known.has(item));
      if (kept.length !== items.length) {
        result[key] = kept;
        removed = true;
      }
    }
  }
  for (const slot of recipe?.slots ?? []) {
    if (slot.describe === "none") continue;
    const items = asDescribedAssets(result[slot.key]);
    const kept = items.filter(
      (item) => item.asset_id === null || known.has(item.asset_id),
    );
    if (kept.length !== items.length) {
      result[slot.key] = kept;
      removed = true;
    }
  }
  return { parameters: result, removed };
}

export function RunForm({
  ref,
  capabilities,
  assets,
  runs = [],
  selectedCapability,
  onSubmitted,
  onRequestAsset,
  disabled = false,
}: {
  ref?: Ref<RunFormHandle>;
  capabilities: PlaygroundCapabilityInfo[];
  assets: PlaygroundAsset[];
  runs?: PlaygroundRun[];
  selectedCapability: PlaygroundCapabilityId | null;
  onSubmitted: (run: PlaygroundRun) => void;
  onRequestAsset: (request: AssetPickRequest) => void;
  disabled?: boolean;
}) {
  const [chorus, setChorus, chorusSaveFailed] = usePlaygroundState(
    "chorus",
    newChorus,
    isChorusDraft,
    restoreChorus,
  );
  const [drafts, setDrafts, saveFailed] = usePlaygroundState<
    Record<string, Record<string, unknown>>
  >(
    "drafts",
    {},
    (value) => isRecord(value) && Object.values(value).every(isRecord),
  );
  const transcripts = useVoiceTranscript(
    capabilities,
    runs,
    onSubmitted,
    (recipeId, voiceId, fill) => {
      if (voiceId) {
        setChorus((current) => ({
          ...current,
          voices: current.voices.map((v) =>
            v.id === voiceId && v.recipeId === recipeId
              ? { ...v, params: fill(v.params) }
              : v,
          ),
        }));
      } else {
        setDrafts((current) =>
          current[recipeId]
            ? { ...current, [recipeId]: fill(current[recipeId]) }
            : current,
        );
      }
    },
  );
  const storageWarning = (chorusSaveFailed || saveFailed) && (
    <p className="playground-warning" role="alert">
      浏览器无法保存草稿，刷新可能丢失修改。
    </p>
  );
  const [notice, setNotice] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [preview, setPreview] = useState<PlaygroundRecipePreview | null>(null);

  const recipe = capabilities.find((item) => item.id === selectedCapability)
    ?.recipe?.recipe;
  const prepared =
    selectedCapability && drafts[selectedCapability]
      ? stripMissingAssets(
          selectedCapability,
          drafts[selectedCapability],
          new Set(assets.map((a) => a.id)),
          recipe,
        )
      : null;
  const values =
    selectedCapability === null
      ? null
      : (prepared?.parameters ??
        (recipe
          ? recipeDefaults(recipe)
          : defaultParameters(selectedCapability)));

  // 轮询每次都会带回新的 recipe 对象；依赖内容而不是引用，且请求返回前保留旧预览，
  // 否则标签映射区会在“还没有选择素材”和列表之间反复切换，整页跟着跳动。
  const previewKey = JSON.stringify([
    selectedCapability,
    recipe ?? null,
    values,
  ]);
  useEffect(() => {
    if (!recipe || selectedCapability === null || values === null) {
      setPreview(null);
      return;
    }
    let stale = false;
    const timer = setTimeout(() => {
      void playgroundApi
        .previewRecipeInputs(
          selectedCapability,
          completeRecipeParameters(recipe, values),
        )
        .then((result) => {
          if (!stale) setPreview(result);
        })
        .catch(() => {
          if (!stale) setPreview(null);
        });
    }, 120);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- previewKey 已覆盖 recipe 与 values 的内容
  }, [previewKey]);

  useImperativeHandle(
    ref,
    () => ({
      prefill(capability, parameters) {
        const known = new Set(assets.map((asset) => asset.id));
        if (capability === "audio.chorus") {
          const draft = prefillChorus(parameters, known);
          setChorus(draft);
          setNotice(
            draft.voices.some((v) => v.direct === null)
              ? DELETED_INPUT_NOTICE
              : null,
          );
          return;
        }
        const prepared = stripMissingAssets(
          capability,
          parameters,
          known,
          capabilities.find((item) => item.id === capability)?.recipe?.recipe,
        );
        setDrafts((current) => ({
          ...current,
          [capability]: prepared.parameters,
        }));
        setSubmitError(null);
        setNotice(prepared.removed ? DELETED_INPUT_NOTICE : null);
      },
      fillSlot(target, assetId) {
        if (target.capability === "audio.chorus") {
          setChorus(addReference(chorus, assetId, capabilities, transcripts));
          setNotice(null);
          return;
        }
        const targetRecipe = capabilities.find(
          (item) => item.id === target.capability,
        )?.recipe?.recipe;
        if (
          targetRecipe?.capability === "speech.synthesize" &&
          !target.list &&
          !target.idList
        ) {
          const before =
            drafts[target.capability] ?? recipeDefaults(targetRecipe);
          const next = transcripts.change(targetRecipe, before, {
            ...before,
            [target.key]: assetId,
          });
          setDrafts((current) => ({ ...current, [target.capability]: next }));
          setNotice(null);
          setSubmitError(null);
          return;
        }
        setDrafts((current) => {
          const base = stripMissingAssets(
            target.capability,
            current[target.capability] ?? {},
            new Set(assets.map((a) => a.id)),
            targetRecipe,
          ).parameters;
          if (target.list !== undefined) {
            const items = asDescribedAssets(base[target.list]);
            return {
              ...current,
              [target.capability]: {
                ...base,
                [target.list]: [
                  ...items,
                  { asset_id: assetId, description: "" },
                ],
              },
            };
          }
          if (target.idList !== undefined) {
            const items = asMaybeIdList(base[target.idList]);
            return {
              ...current,
              [target.capability]: {
                ...base,
                [target.idList]: [...items, assetId],
              },
            };
          }
          return {
            ...current,
            [target.capability]: {
              ...base,
              [target.key]: assetId,
              ...(target.capability === "video.extract_frame" &&
              base.video_asset_id !== assetId
                ? { frame_index: null }
                : {}),
            },
          };
        });
        setSubmitError(null);
        setNotice(null);
      },
    }),
    [assets, capabilities, drafts, chorus, transcripts],
  );

  function update(next: Record<string, unknown>) {
    if (selectedCapability === null) return;
    const updated =
      recipe && values ? transcripts.change(recipe, values, next) : next;
    setDrafts((current) => ({ ...current, [selectedCapability]: updated }));
    setSubmitError(null);
  }

  async function submitParameters(
    capability: PlaygroundCapabilityId,
    parameters: Record<string, unknown>,
  ): Promise<PlaygroundRun> {
    const run = await playgroundApi.submitRun(capability, parameters, null);
    return run;
  }

  async function submit() {
    if (selectedCapability === null || values === null) return;
    const capability = selectedCapability;
    const error = recipe
      ? recipeParametersError(recipe, values)
      : parametersError(capability, values);
    if (error !== null) {
      setSubmitError(error);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      onSubmitted(
        await submitParameters(
          capability,
          recipe
            ? completeRecipeParameters(recipe, values)
            : completeParameters(capability, values),
        ),
      );
    } catch (caught) {
      setSubmitError(submitErrorMessage(caught));
    } finally {
      setSubmitting(false);
    }
  }

  async function separateBoth() {
    if (selectedCapability === null || !recipe || values === null) return;
    const stemField = recipe.params.find(
      (field) => field.role === "audio_stem",
    );
    if (!stemField) return;
    const error = recipeParametersError(recipe, values);
    if (error !== null) {
      setSubmitError(error);
      return;
    }
    setSubmitting(true);
    setSubmitError(null);
    try {
      let last: PlaygroundRun | null = null;
      for (const stem of stemField.options.map((option) => option.id)) {
        last = await submitParameters(selectedCapability, {
          ...completeRecipeParameters(recipe, values),
          [stemField.key]: stem,
        });
      }
      if (last !== null) onSubmitted(last);
    } catch (caught) {
      setSubmitError(submitErrorMessage(caught));
    } finally {
      setSubmitting(false);
    }
  }

  async function submitBatch(variants: Array<Record<string, unknown>>) {
    if (selectedCapability === null) return;
    setSubmitting(true);
    setSubmitError(null);
    let last: PlaygroundRun | null = null;
    try {
      // 逐条提交；任何一条被拒绝即停止，已提交的 run 保留在运行流里。
      for (const variant of variants) {
        last = await submitParameters(selectedCapability, variant);
      }
    } catch (caught) {
      setSubmitError(submitErrorMessage(caught));
    } finally {
      setSubmitting(false);
      if (last !== null) onSubmitted(last);
    }
  }

  const capability =
    capabilities.find((item) => item.id === selectedCapability) ?? null;
  const Form =
    selectedCapability === null
      ? null
      : (CAPABILITY_FORMS[selectedCapability] ?? null);
  const clientError =
    selectedCapability === null || values === null
      ? "请选择左侧能力。"
      : recipe
        ? recipeParametersError(recipe, values)
        : parametersError(selectedCapability, values);
  const isSync = capability?.execution === "sync";
  const batch =
    selectedCapability === null || values === null || recipe
      ? null
      : batchVariants(selectedCapability, values);
  const formDisabled = disabled || submitting;

  if (capability?.id === "audio.chorus") {
    return (
      <section className="playground-column" aria-label="参数表单">
        <h2>{capability.label}</h2>
        {storageWarning}
        <p className="playground-wire-key">{capability.id}</p>
        {notice && <p className="playground-warning">{notice}</p>}
        <FormProvider
          assets={assets}
          requestAsset={onRequestAsset}
          disabled={formDisabled}
        >
          <ChorusForm
            draft={chorus}
            setDraft={setChorus}
            capabilities={capabilities}
            runs={runs}
            transcripts={transcripts}
            onSubmitted={onSubmitted}
            setSubmitting={setSubmitting}
          />
        </FormProvider>
      </section>
    );
  }

  return (
    <section className="playground-column" aria-label="参数表单">
      <h2>参数</h2>
      {storageWarning}
      {capability === null || (Form === null && !recipe) || values === null ? (
        <p className="playground-hint">请选择左侧能力。</p>
      ) : (
        <FormProvider
          assets={assets}
          requestAsset={onRequestAsset}
          disabled={formDisabled}
        >
          <p className="playground-wire-key">{capability.id}</p>
          {notice === null && !prepared?.removed ? null : (
            <p className="playground-warning">
              {notice ?? DELETED_INPUT_NOTICE}
            </p>
          )}
          {clientError === null ? null : (
            <p className="playground-error" role="alert">
              {clientError}
            </p>
          )}
          {submitError === null ? null : (
            <p className="playground-error" role="alert">
              {submitError}
            </p>
          )}
          {recipe ? (
            <RecipeForm
              key={recipe.id}
              recipe={recipe}
              preview={preview}
              transcriptControl={transcripts.control(
                recipe,
                values,
                formDisabled,
              )}
              values={values}
              onChange={update}
              disabled={formDisabled}
            />
          ) : Form ? (
            <Form values={values} onChange={update} disabled={formDisabled} />
          ) : null}
          <div className="playground-form-actions">
            <button
              type="button"
              className="primary-button"
              disabled={formDisabled || clientError !== null}
              onClick={() => void submit()}
            >
              {submitting ? (isSync ? "处理中…" : "提交中…") : "提交"}
            </button>
            {recipe?.params.some(
              (field) =>
                field.role === "audio_stem" && field.options.length === 2,
            ) ? (
              <button
                type="button"
                className="secondary-button"
                disabled={formDisabled || clientError !== null}
                onClick={() => void separateBoth()}
              >
                分离两轨
              </button>
            ) : null}
            {batch === null ? null : (
              <button
                type="button"
                className="secondary-button"
                disabled={formDisabled || clientError !== null}
                onClick={() => void submitBatch(batch.variants)}
              >
                {batch.label}
              </button>
            )}
          </div>
          <p className="playground-hint">{QUEUE_NOTICE}</p>
        </FormProvider>
      )}
    </section>
  );
}

function submitErrorMessage(caught: unknown): string {
  return caught instanceof SlatehandApiError
    ? caught.message
    : "提交失败，请重试。";
}
