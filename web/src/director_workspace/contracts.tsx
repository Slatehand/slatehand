import type { SubtitleMode } from "../api/subtitles";
import type { LocationChange, LocationImpact } from "../api/location";
import { createContext } from "react";
import type {
  AudioEffectSettings,
  AudioGenerationSettings,
  AudioTrimSettings,
  AudioGainSettings,
  CharacterCard,
  CharacterCardDraft,
  ImageAssetCategory,
  NarrationCue,
  NarrationLanguage,
  NarratorProfile,
  ProjectExperienceChange,
  ProjectSummary,
  Scene,
  StructuredDirectorSnapshot,
  KeyframeCharacterReference,
} from "../api";
import type { VideoFrameInfo } from "./shared";
export type CardKind = "characters";
/** 顶栏生成进度列表请求打开的故事位置；nonce 区分重复点击同一位置。 */
export interface StoryNavigationRequest {
  target: import("../api/projection").StoryTarget;
  nonce: number;
}
export interface StructuredDirectorWorkspaceProps {
  project: ProjectSummary;
  snapshot: StructuredDirectorSnapshot;
  busy: boolean;
  pending: string | null;
  pendingSegmentVideoId?: string | null;
  error: string | null;
  globalReferencesOpen?: boolean;
  storyNavigationRequest?: StoryNavigationRequest | null;
  toolbarTarget?: HTMLElement | null;
  actions?: WorkspaceActions;
}

export interface WorkspaceActions {
  onUpdateDirectorPlan: (directorPlanMarkdown: string) => Promise<boolean>;
  onChangeProjectExperience: (change: ProjectExperienceChange, revision: number) => Promise<boolean>;
  onPreviewLocationChange?: (
    change: LocationChange,
    revision: number,
  ) => Promise<LocationImpact>;
  onApplyLocationChange?: (
    change: LocationChange,
    revision: number,
  ) => Promise<boolean>;
  onPreviewScriptChange?: (
    change: import("../api").ScriptChange,
    revision: number,
  ) => Promise<import("../api").ScriptImpact>;
  onApplyScriptChange?: (
    change: import("../api").ScriptChange,
    revision: number,
  ) => Promise<boolean>;
  onGenerateLocationImage?: (imageId: string) => void;
  onCaptureLocationPanorama?: (
    panoramaImageId: string,
    name: string,
    description: string,
    yawDeg: number,
    pitchDeg: number,
    hfovDeg: number,
  ) => void;
  onCloseGlobalReferences?: () => void;
  onConfirmReferences: () => void;
  onSaveScript: (scenes: Scene[], expectedRevision?: number) => void;
  onConfirmScript: () => void;
  onSaveNarrationCue: (sceneId: string, cue: NarrationCue) => void;
  onGenerateNarration: (
    sceneId: string,
    cueId: string,
    language: NarrationLanguage,
  ) => void;
  onGenerateNarrationBatch: () => void;
  onSelectNarrationAudio: (
    sceneId: string,
    cueId: string,
    generationId: string,
  ) => void;
  onClearNarrationAudioSelection: (
    sceneId: string,
    cueId: string,
    language: NarrationLanguage,
  ) => void;
  onGenerateDialogue?: (dialogueLineId: string) => void;
  onGenerateDialogueBatch?: () => void;
  onSelectDialogueAudio?: (
    dialogueLineId: string,
    generationId: string,
  ) => void;
  onMixDialogue?: (lineId: string, starts: Record<string, number>) => void;
  onSelectDialogueAsset?: (dialogueLineId: string, assetId: string) => void;
  onClearDialogueAudioSelection?: (dialogueLineId: string) => void;
  onSaveDialogueRecipeParams?: (
    dialogueLineId: string,
    recipeParams: Record<string, unknown>,
  ) => void;
  onSetDialogueTiming?: (
    segmentId: string,
    starts: Record<string, number>,
    durationSeconds: number,
  ) => void;
  onAutoCalibrateDialogueTimings?: () => void;
  onGenerateSceneAnimatic?: (sceneId: string) => void;
  onPreviewSeam?: (sceneId: string, rightId: string, generationId: string | null, signal: AbortSignal) => Promise<Blob>;
  onGenerateSeamRepair?: (sceneId: string, rightId: string) => Promise<boolean>;
  onChooseSeamRepair?: (sceneId: string, rightId: string, generationId: string | null) => Promise<boolean>;
  onGenerateSceneFinal?: (
    sceneId: string,
    videoAudioVolume?: number,
    narrationAudioVolume?: number,
    subtitleMode?: SubtitleMode,
  ) => void;
  onUnlockVisualProduction: () => void;
  onReferenceImageAction?: (
    name: string,
    arguments_: Record<string, unknown>,
  ) => void;
  onSaveKeyframe: (
    keyframeId: string,
    segmentId: string,
    promptText: string,
    visibleCharacterIds: string[],
    characterReferences: KeyframeCharacterReference[],
    referenceAssetIds: string[],
  ) => void;
  onGenerateKeyframe: (keyframeId: string) => void;
  onSelectKeyframe: (keyframeId: string, assetId: string) => void;
  onClearKeyframeSelection?: (keyframeId: string) => void;
  onSetKeyframeExtractionSuggested?: (
    keyframeId: string,
    suggested: boolean,
  ) => void;
  onSetKeyframeReuseSuggestion?: (
    keyframeId: string,
    sourceKeyframeId: string | null,
  ) => void;
  onSaveSegmentKeyframeReferences: (
    segmentId: string,
    assetIds: string[],
  ) => void;
  onSaveSegmentKeyframeActivation: (
    segmentId: string,
    startEnabled: boolean,
    endEnabled: boolean,
  ) => void;
  onPreviewSegmentVideoInputs?: (
    segmentId: string,
    inputs: import("../api").RecipeInputs,
  ) => Promise<import("../api").VideoRecipeState>;
  onSaveSegmentVideoInputs?: (
    segmentId: string,
    promptText: string,
    inputs: import("../api").RecipeInputs,
  ) => void;
  onSaveSegmentVideoRecipe?: (segmentId: string, recipeId: string) => void;
  onSaveSegmentKeyframeBoundary?: (segmentId: string, shared: boolean) => void;
  onExtractKeyframeVideoFrame?: (
    keyframeId: string,
    sourceVideoAssetId: string,
    frameIndex: number,
  ) => void;
  onLoadVideoFrameInfo?: (assetId: string) => Promise<VideoFrameInfo>;
  onGenerateSegmentVideo?: (segmentId: string, seed?: string) => void;
  onGenerateVideoBatch?: (
    sceneId: string | null,
    includeSelected: boolean,
  ) => Promise<import("../api").VideoBatchResult | null>;
  onAttachSegmentVideoCandidate?: (segmentId: string, assetId: string) => void;
  onSelectSegmentVideo?: (segmentId: string, assetId: string) => void;
  onClearSegmentVideoSelection?: (segmentId: string) => void;
  onClearSegmentVideoUpscale?: (segmentId: string) => void;
  onUpscaleSegmentVideo?: (segmentId: string) => void;
  onGenerateFinalVideo?: () => void;
  onSelectFinalVideo?: (generationId: string) => void;
  onClearFinalSelection?: () => void;
  onApproveFinalVideo?: () => void;
  onReopenVideoProduction?: () => void;
  onAddCharacter: (card: Omit<CharacterCard, "id">) => void;
  onUpdateCharacter: (card: CharacterCardDraft) => void;
  onUpdateNarrator: (profile: NarratorProfile) => void;
  onDiscard: (kind: CardKind, cardId: string) => void;
  onImportImage: (files: File[], category: ImageAssetCategory) => void;
  onImportMedia: (files: File[]) => void;
  onDeleteAsset: (assetId: string) => void;
  onDeleteAssets: (assetIds: string[]) => void;
  onGenerateAudio: (settings: AudioGenerationSettings) => Promise<boolean>;
  onTranscribeAudio: (assetId: string) => Promise<string>;
  onTrimAudio: (
    assetId: string,
    settings: AudioTrimSettings,
  ) => Promise<boolean>;
  onApplyAudioEffect: (assetId: string, settings: AudioEffectSettings) => void;
  onSeparateVideoAudio: (assetId: string) => void;
  onExtractVideoFrame?: (assetId: string, frameIndex: number) => void;
  onRemixVideoAudio: (
    assetId: string,
    voiceAssetId: string,
    backgroundAssetId: string,
    voiceGain: AudioGainSettings,
    backgroundGain: AudioGainSettings,
  ) => Promise<boolean>;
  // Playground → 项目复制完成后，请求外层重新读取项目快照。
  onRefreshProjectSnapshot?: () => void;
  onUploadVoice: (cardId: string, file: File) => void;
  onUploadNarratorVoice: (
    narratorId: string,
    language: NarrationLanguage,
    file: File,
  ) => void;
  // promptText 为 null 时由 Core 编译版式提示词；非 null 是人类编辑过的完整提示词，原样提交。
  onGenerateLookSheet: (
    cardId: string,
    lookId: string,
    identityAssetIds: string[],
    promptText: string | null,
  ) => void;
  onPreviewLookSheet: (
    cardId: string,
    lookId: string,
    identityAssetIds: string[],
  ) => Promise<string>;
  onSelectLookSheet: (
    cardId: string,
    lookId: string,
    generationId: string,
  ) => void;
  onSelectLookAsset: (cardId: string, lookId: string, assetId: string) => void;
  onClearLookAsset?: (cardId: string, lookId: string) => void;
  onDesignVoice: (
    cardId: string,
    voiceDescription: string,
    sampleText: string,
    seed: number,
  ) => void;
  onDesignNarratorVoice: (
    narratorId: string,
    language: NarrationLanguage,
    voiceDescription: string,
    sampleText: string,
    seed: number,
  ) => void;
  onAttachNarratorVoice: (narratorId: string, generationId: string) => void;
  onAttachVoice: (cardId: string, generationId: string) => void;
  onCancelGeneration: (generationId: string) => void;
  onDismissGeneration: (generationId: string) => void;
}

export type WorkspaceFlatProps = Omit<
  StructuredDirectorWorkspaceProps,
  "actions"
> &
  WorkspaceActions;
export const WorkspaceActionsContext = createContext<WorkspaceActions | null>(
  null,
);

export type ImportImageHandler = (
  files: File[],
  category: ImageAssetCategory,
) => void;
