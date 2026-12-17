import { ChatHistory } from "./chat-history";
import type { Conversations } from "./use-conversations";

export function ConversationList({
  chat,
  locked,
}: {
  chat: Conversations;
  locked: boolean;
}) {
  return (
    <div>
      <fieldset
        disabled={locked || chat.loading || chat.writing}
        className="min-w-0 disabled:opacity-60"
      >
        <ChatHistory
          chats={chat.rows}
          active={chat.active?.id ?? ""}
          open={chat.open}
          create={chat.create}
          rename={chat.change}
          remove={(id) => void chat.change(id)}
        />
        {chat.local.length > 0 && (
          <section className="mt-5">
            <h2 className="mb-1 text-xs text-subtle">Unsent drafts</h2>
            {chat.local.map(([id, text]) => (
              <button
                type="button"
                className="block w-full truncate py-2 text-left text-sm text-muted hover:text-ink"
                key={id}
                onClick={() => chat.resume(id)}
              >
                {text}
              </button>
            ))}
          </section>
        )}
        {chat.cursor && (
          <button
            type="button"
            className="mt-4 text-sm text-accent"
            onClick={() => void chat.refresh(chat.cursor ?? undefined)}
          >
            Older chats
          </button>
        )}
        <div className="mt-5 flex flex-wrap gap-3 border-t border-line pt-4 text-xs text-muted">
          <button type="button" onClick={() => void chat.refresh()}>
            Refresh list
          </button>
          {chat.active && (
            <button
              type="button"
              className="text-accent"
              onClick={chat.standalone}
            >
              Single question
            </button>
          )}
        </div>
      </fieldset>
      {chat.loading && (
        <p role="status" className="py-2 text-sm text-muted">
          Opening chat…
        </p>
      )}
      {chat.listError && (
        <p role="alert" className="py-2 text-sm text-warning">
          Could not load chats. Refresh the list to retry.
        </p>
      )}
      {chat.error && (
        <p role="alert" className="py-2 text-sm text-warning">
          {chat.error}
        </p>
      )}
    </div>
  );
}
