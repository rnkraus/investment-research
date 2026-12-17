import { useEffect, useRef, useState } from "react";
type Chat = { id: string; title: string; group: string };
import { IncognitoButton } from "./incognito-button";
import { RowMenu } from "./row-menu";

export function ChatHistory({
  chats,
  active,
  open,
  create,
  incognito,
  toggleIncognito,
  rename,
  remove,
}: {
  chats: readonly Chat[];
  active: string;
  open: (id: string) => void;
  create: () => void;
  incognito: boolean;
  toggleIncognito: () => void;
  rename: (id: string, title: string) => void;
  remove: (id: string) => void;
}) {
  const [edit, setEdit] = useState<{
    chat: Chat;
    action: "Rename" | "Delete";
  }>();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    if (edit) dialog.current?.showModal();
  }, [edit]);
  return (
    <>
      <div className="flex items-center gap-2">
        <button
          className="flex w-full items-center justify-center gap-2 rounded-xl bg-accent-solid py-2.5 text-sm font-semibold text-on-accent hover:bg-accent-solid-hover"
          onClick={create}
        >
          <svg
            aria-hidden="true"
            width="17"
            height="17"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
          >
            <path d="M12 5H6a3 3 0 0 0-3 3v10a3 3 0 0 0 3 3h10a3 3 0 0 0 3-3v-6M10 14l1-4 8-8 3 3-8 8z" />
          </svg>
          New chat
        </button>
        <IncognitoButton active={incognito} onClick={toggleIncognito} />
      </div>
      {Array.from(new Set(chats.map((c) => c.group))).map((group) => (
        <section className="mt-6" key={group}>
          <h2 className="mb-1.5 px-2 text-xs font-medium text-subtle">
            {group}
          </h2>
          {chats
            .filter((c) => c.group === group)
            .map((chat) => (
              <div
                key={chat.id}
                className={`group relative my-0.5 flex items-center rounded-lg hover:bg-surface-raised ${active === chat.id ? "bg-surface-raised text-ink" : "text-muted"}`}
              >
                <button
                  aria-current={active === chat.id ? "page" : undefined}
                  className="min-w-0 flex-1 truncate px-2 py-2.5 text-left text-sm"
                  onClick={() => open(chat.id)}
                  title={chat.title}
                >
                  {chat.title}
                </button>
                <RowMenu
                  label={`Actions for ${chat.title}`}
                  pinned={active === chat.id}
                  actions={(["Rename", "Delete"] as const).map((action) => ({
                    label: action,
                    danger: action === "Delete",
                    onSelect: () => setEdit({ chat, action }),
                  }))}
                />
              </div>
            ))}
        </section>
      ))}
      <dialog
        ref={dialog}
        aria-labelledby="edit-title"
        className="m-auto w-[min(90vw,24rem)] rounded-2xl border border-line-strong bg-surface p-6 text-ink shadow-2xl backdrop:bg-black/60"
        onClose={() => setEdit(undefined)}
      >
        {edit && (
          <form
            key={edit.chat.id + edit.action}
            onSubmit={(e) => {
              e.preventDefault();
              const title = String(
                new FormData(e.currentTarget).get("title") ?? "",
              ).trim();
              if (edit.action === "Delete") remove(edit.chat.id);
              else if (title) rename(edit.chat.id, title);
              else return;
              dialog.current?.close();
            }}
          >
            <h2 id="edit-title" className="text-lg font-semibold">
              {edit.action} chat{edit.action === "Delete" ? "?" : ""}
            </h2>
            {edit.action === "Rename" ? (
              <input
                className="my-4 w-full rounded-lg border border-line-strong bg-canvas p-3"
                aria-label="Chat title"
                name="title"
                defaultValue={edit.chat.title}
                required
                pattern=".*\S.*"
                maxLength={120}
              />
            ) : (
              <p className="my-4 text-sm leading-6 text-muted">
                Permanently delete “{edit.chat.title}” and all its messages?
                This cannot be undone. Your documents will stay in the archive.
              </p>
            )}
            <div className="flex justify-end gap-3 text-sm">
              <button
                type="button"
                className="rounded-lg px-3 py-2 text-muted"
                onClick={() => dialog.current?.close()}
              >
                Cancel
              </button>
              <button
                className={`rounded-lg px-4 py-2 font-semibold ${edit.action === "Delete" ? "bg-danger text-canvas" : "bg-accent-solid text-on-accent"}`}
              >
                {edit.action === "Delete" ? "Delete" : "Save"}
              </button>
            </div>
          </form>
        )}
      </dialog>
    </>
  );
}
