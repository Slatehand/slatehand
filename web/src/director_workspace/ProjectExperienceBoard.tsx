import { useState } from "react";
import type { ProjectExperienceChange, ProjectExperienceEntry } from "../api";
import { DismissibleDialog } from "../DismissibleDialog";

interface ProjectExperienceBoardProps {
  entries: ProjectExperienceEntry[];
  revision: number;
  canEdit: boolean;
  busy: boolean;
  error: string | null;
  onChange: (change: ProjectExperienceChange, revision: number) => Promise<boolean>;
  onClose: () => void;
}

export function ProjectExperienceBoard({
  entries,
  revision,
  canEdit,
  busy,
  error,
  onChange,
  onClose,
}: ProjectExperienceBoardProps) {
  const [draft, setDraft] = useState<{ entry: ProjectExperienceEntry | null; text: string } | null>(null);
  const [deleting, setDeleting] = useState<ProjectExperienceEntry | null>(null);
  const [attempted, setAttempted] = useState(false);
  const originalEntry = draft?.entry;
  const currentEntry = originalEntry && entries.find((entry) => entry.id === originalEntry.id);
  const draftChanged = Boolean(originalEntry && currentEntry?.text !== originalEntry.text);
  const deleteChanged = deleting !== null && !entries.some(
    (entry) => entry.id === deleting.id && entry.text === deleting.text,
  );
  const controlsUnavailable = busy || draft !== null || deleting !== null;

  async function commit(change: ProjectExperienceChange) {
    setAttempted(true);
    if (await onChange(change, revision)) {
      cancel();
    }
  }

  function cancel() {
    setDraft(null);
    setDeleting(null);
    setAttempted(false);
  }

  return (
    <div className="director-plan-backdrop">
      <DismissibleDialog
        className="director-plan-reader project-experience-board"
        aria-modal="true"
        aria-label="项目经验板"
        onClose={onClose}
      >
        <header>
          <h2>项目经验板</h2>
          <div className="director-plan-actions">
            {canEdit && (
              <button
                className="primary-button"
                type="button"
                disabled={controlsUnavailable}
                onClick={() => setDraft({ entry: null, text: "" })}
              >
                新增经验
              </button>
            )}
            <button className="secondary-button" type="button" onClick={onClose}>
              关闭
            </button>
          </div>
        </header>
        <div className="project-experience-content">
          {attempted && error && <p className="reference-error" role="alert">{error}</p>}
          {draft && (
            <form
              className="project-experience-editor"
              onSubmit={(event) => {
                event.preventDefault();
                if (!canEdit || busy || draftChanged || !draft.text.trim()) return;
                void commit(draft.entry
                  ? { kind: "edit", entryId: draft.entry.id, text: draft.text.trim() }
                  : { kind: "add", text: draft.text.trim() });
              }}
            >
              <label>
                经验正文
                <textarea
                  autoFocus
                  value={draft.text}
                  disabled={busy}
                  onChange={(event) => setDraft({ ...draft, text: event.target.value })}
                />
              </label>
              {draftChanged && (
                <p role="status">{currentEntry
                  ? "此条经验已更新。请查看下方的最新正文，再继续保存。"
                  : "此条经验已被删除。"}</p>
              )}
              <div className="director-plan-actions">
                <button className="secondary-button" type="button" disabled={busy} onClick={cancel}>
                  取消
                </button>
                {draftChanged && currentEntry && (
                  <button className="secondary-button" type="button" disabled={busy}
                    onClick={() => setDraft({ ...draft, entry: currentEntry })}>
                    采用最新版本为编辑基准
                  </button>
                )}
                <button className="primary-button" type="submit"
                  disabled={!canEdit || busy || draftChanged || !draft.text.trim()}>
                  保存经验
                </button>
              </div>
            </form>
          )}
          {deleting && (
            <div className="project-experience-editor" role="group" aria-label="删除经验确认">
              <p>{deleteChanged ? "这条经验已更新或删除，请重新选择。" : "删除这条经验？"}</p>
              <p className="project-experience-text">{deleting.text}</p>
              <div className="director-plan-actions">
                <button className="secondary-button" type="button" disabled={busy} onClick={cancel}>
                  取消
                </button>
                <button className="secondary-button project-experience-delete" type="button" disabled={!canEdit || busy || deleteChanged}
                  onClick={() => void commit({ kind: "delete", entryId: deleting.id })}>
                  确认删除
                </button>
              </div>
            </div>
          )}
          {entries.length === 0 ? (
            !draft && <p className="project-experience-empty">还没有项目经验。可以记录制作本片时学到的教训和验证过的做法。</p>
          ) : (
            <ul className="project-experience-list">
              {entries.map((entry) => (
                <li key={entry.id}>
                  <p className="project-experience-text">{entry.text}</p>
                  {canEdit && (
                    <div className="director-plan-actions">
                      <button className="secondary-button" type="button" disabled={controlsUnavailable}
                        onClick={() => setDraft({ entry, text: entry.text })}>
                        编辑
                      </button>
                      <button className="secondary-button" type="button" disabled={controlsUnavailable}
                        onClick={() => setDeleting(entry)}>
                        删除
                      </button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </DismissibleDialog>
    </div>
  );
}
