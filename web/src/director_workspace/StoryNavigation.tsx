import type { ReactNode } from "react";
import { Fragment, useEffect, useState } from "react";
import type { Scene } from "../api";
import type { StoryTarget } from "../api/projection";
import { narrationCueFullySelected } from "./narration";
import { segmentShotLabel } from "./script_index";

export type SegmentPendingGenerationItem = "对白音频" | "视频";

export function StoryNavigation({
  scenes,
  title,
  target,
  timingConfirmed,
  softDurationLimits = {},
  pendingGenerationItems = {},
  onChoose,
  renderSeamRepair,
  children,
}: {
  scenes: Scene[];
  title: string;
  target: StoryTarget | null;
  timingConfirmed: boolean;
  /** Core 视频 recipe 声明的软时长上限；没有该 recipe 时为空。 */
  softDurationLimits?: Record<string, number | null | undefined>;
  /** 由当前快照中的对白与视频选择事实投影出的待生成项目。 */
  pendingGenerationItems?: Record<string, SegmentPendingGenerationItem[]>;
  onChoose: (target: StoryTarget | null) => void;
  renderSeamRepair?: (scene: Scene, segmentId: string, segmentIndex: number) => ReactNode;
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const scene = scenes.find((item) => item.id === target?.sceneId);
  const choose = (value: StoryTarget | null) => {
    onChoose(value);
    setOpen(false);
  };
  const duration = (seconds: number | null) => {
    if (!timingConfirmed || seconds === null) return "N/A";
    return `${seconds.toFixed(2).replace(/\.?0+$/, "")} 秒`;
  };
  const totalDuration = (values: number[]) =>
    values.length ? values.reduce((sum, value) => sum + value, 0) : null;
  useEffect(() => {
    setOpen(false);
  }, [target?.id]);
  return (
    <section className="story-reader" aria-label="故事工作台">
      <button
        className="story-navigation-toggle secondary-button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
      >
        故事位置
      </button>
      <nav
        className={`story-reader-nav ${open ? "is-mobile-open" : ""}`}
        aria-label="故事层级"
        onKeyDown={(event) => {
          if (!event.currentTarget.contains(event.target as Node)) return;
          if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
            const buttons = Array.from(
              (
                document.activeElement?.closest(
                  "[data-story-navigation-scope], .story-reader-column",
                ) ??
                event.currentTarget
              ).querySelectorAll<HTMLButtonElement>("button"),
            );
            const i = buttons.indexOf(
              document.activeElement as HTMLButtonElement,
            );
            const next =
              event.key === "Home"
                ? 0
                : event.key === "End"
                  ? buttons.length - 1
                  : Math.max(
                      0,
                      Math.min(
                        buttons.length - 1,
                        i + (event.key === "ArrowDown" ? 1 : -1),
                      ),
                    );
            buttons[next]?.focus();
            event.preventDefault();
          }
        }}
      >
        <p className="eyebrow">{title}</p>
        <button
          className="story-reader-back"
          aria-current={!target ? "page" : undefined}
          onClick={() => choose(null)}
        >
          项目概览
        </button>
        <div className="story-reader-columns is-expanded">
          <section
            className="story-reader-tree is-two-level"
            aria-label="场景与片段树"
          >
            <div className="story-reader-tree-head">
              <h2>场景</h2>
              <h2>生成片段</h2>
            </div>
            <ol
              className="story-reader-tree-rows"
              data-story-navigation-scope
            >
              {scenes.map((s, sceneIndex) => (
                <li
                  className={`story-reader-scene-branch ${scene?.id === s.id ? "is-current-path" : ""}`}
                  key={s.id}
                >
                  <div className="story-reader-tree-parent story-reader-scene-node">
                    <button
                      aria-current={
                        target?.level !== "segment" && scene?.id === s.id
                          ? "page"
                          : undefined
                      }
                      onClick={() =>
                        choose({ level: "scene", sceneId: s.id, id: s.id })
                      }
                    >
                      <small>
                        场景 {sceneIndex + 1} ·{" "}
                        {s.driver === "narration" ? "旁白" : "戏剧"} · {s.shots.length} 个镜头
                      </small>
                      {s.narration_cues.some((cue) => !narrationCueFullySelected(cue)) && (
                        <small className="story-reader-pending" role="note">
                          <span className="story-reader-pending-item is-audio">旁白音频待选</span>
                        </small>
                      )}
                      <span>{s.title}</span>
                      <b aria-hidden="true">›</b>
                      <small className="story-reader-duration">
                        {duration(
                          totalDuration(
                            s.segments.map((segment) => segment.duration_estimate_seconds),
                          ),
                        )}
                      </small>
                    </button>
                  </div>
                  <ol
                    className="story-reader-tree-children"
                    aria-label={`场景 ${sceneIndex + 1} 的生成片段`}
                  >
                    {s.segments.map((segment, segmentIndex) => {
                      const softLimit = softDurationLimits[segment.id];
                      const pendingItems = pendingGenerationItems[segment.id] ?? [];
                      const exceedsSoft =
                        softLimit !== null &&
                        softLimit !== undefined &&
                        segment.duration_estimate_seconds > softLimit;
                      const seamRepair = s.seam_repairs?.some((boundary) => boundary.right_segment_id === segment.id)
                        ? renderSeamRepair?.(s, segment.id, segmentIndex)
                        : null;
                      return (
                        <Fragment key={segment.id}>
                          {seamRepair && <li className="story-reader-seam">{seamRepair}</li>}
                          <li>
                            <button
                              className={
                                exceedsSoft || pendingItems.length
                                  ? "has-status-lines"
                                  : undefined
                              }
                              aria-current={
                                target?.id === segment.id ? "page" : undefined
                              }
                              onClick={() =>
                                choose({
                                  level: "segment",
                                  sceneId: s.id,
                                  id: segment.id,
                                })
                              }
                            >
                              <small>
                                片段 {segmentIndex + 1} · {segmentShotLabel(s, segment)}
                              </small>
                              {exceedsSoft ? (
                                <small className="story-reader-warning is-video-duration">
                                  超过 {softLimit} 秒软约束
                                </small>
                              ) : null}
                              {pendingItems.length ? (
                                <small className="story-reader-pending" role="note">
                                  待生成项目：
                                  {pendingItems.map((item, index) => (
                                    <Fragment key={item}>
                                      {index ? "、" : ""}
                                      <span
                                        className={`story-reader-pending-item ${item === "对白音频" ? "is-audio" : "is-video"}`}
                                      >
                                        {item}
                                      </span>
                                    </Fragment>
                                  ))}
                                </small>
                              ) : null}
                              <span>{segment.action}</span>
                              <small className="story-reader-duration">
                                {duration(segment.duration_estimate_seconds)}
                              </small>
                            </button>
                          </li>
                        </Fragment>
                      );
                    })}
                    {!s.segments.length ? (
                      <li className="story-reader-tree-empty">
                        <p>镜头与片段尚未规划</p>
                      </li>
                    ) : null}
                  </ol>
                </li>
              ))}
              {!scenes.length ? (
                <li className="story-reader-scene-branch story-reader-tree-empty">
                  <p>场景尚未规划</p>
                  <p>片段尚未规划</p>
                </li>
              ) : null}
            </ol>
          </section>
        </div>
      </nav>
      <article className="story-reader-page">{children}</article>
    </section>
  );
}
