"use client";

import { useEffect, useRef, useState } from "react";
import { apiClient } from "@/lib/api/client";
import type {
  Admission,
  Conversation,
  Summary,
  Turn,
} from "@/lib/api/conversations";

const api = apiClient.conversations;
type Active = {
  key: string;
  id?: string;
  title: string;
  turns: readonly Turn[];
  waiting?: boolean;
  incognito?: boolean;
};
const blank = (): Active => ({
  key: "draft-" + crypto.randomUUID(),
  title: "New chat",
  turns: [],
});

function period(value: string) {
  const start = new Date();
  start.setHours(0, 0, 0, 0);
  const time = Date.parse(value);
  if (time >= start.getTime()) return "Today";
  start.setDate(start.getDate() - 1);
  if (time >= start.getTime()) return "Yesterday";
  start.setDate(start.getDate() - 6);
  return time >= start.getTime() ? "Previous 7 days" : "Earlier";
}

export function useConversations(onSwitch: (detail?: Conversation) => void) {
  const [active, setActive] = useState<Active>({
    key: "draft-initial",
    title: "New chat",
    turns: [],
  });
  const [privateDraft, setPrivateDraft] = useState("");
  const [rows, setRows] = useState<readonly Summary[]>([]);
  const [cursor, setCursor] = useState<string | null>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [listError, setListError] = useState(false);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [writing, setWriting] = useState(false);
  const list = useRef<AbortController | null>(null);
  const read = useRef<AbortController | null>(null);
  useEffect(
    () => () => {
      list.current?.abort();
      read.current?.abort();
    },
    [],
  );
  async function refresh(next?: string) {
    list.current?.abort();
    const request = new AbortController();
    list.current = request;
    setListError(false);
    try {
      const page = await api.list(next, request.signal);
      if (request.signal.aborted) return;
      setRows((old) =>
        next
          ? [...new Map([...old, ...page.items].map((r) => [r.id, r])).values()]
          : page.items,
      );
      setCursor(page.next_cursor);
    } catch {
      if (!request.signal.aborted) setListError(true);
    }
  }
  function switchTo(next: Active, detail?: Conversation) {
    read.current?.abort();
    setLoading(false);
    setError("");
    setPrivateDraft("");
    setActive(next);
    onSwitch(detail);
  }
  function create() {
    switchTo(blank());
  }
  async function open(id: string) {
    read.current?.abort();
    const request = new AbortController();
    read.current = request;
    setLoading(true);
    setError("");
    try {
      const detail = await api.read(id, request.signal);
      if (!request.signal.aborted)
        switchTo(
          { key: id, id, title: detail.title, turns: detail.turns },
          detail,
        );
    } catch {
      if (!request.signal.aborted) {
        setLoading(false);
        setError("Could not open this chat. Refresh the list and try again.");
      }
    }
  }
  async function change(id: string, title?: string) {
    setWriting(true);
    setError("");
    try {
      if (title !== undefined) {
        const updated = await api.rename(id, title);
        setRows((old) => old.map((r) => (r.id === id ? updated : r)));
        setActive((old) =>
          old?.id === id ? { ...old, title: updated.title } : old,
        );
      } else {
        await api.remove(id);
        setDrafts((old) => {
          const copy = { ...old };
          delete copy[id];
          return copy;
        });
        setRows((old) => old.filter((r) => r.id !== id));
        if (active?.id === id) create();
      }
      void refresh();
    } catch {
      setError(
        "Chat could not be changed. Refresh and retry when no turn is running.",
      );
    } finally {
      setWriting(false);
    }
  }
  const key = active.id ?? active.key;
  function draft(text: string) {
    if (active.incognito) return setPrivateDraft(text);
    setDrafts((old) => ({ ...old, [key]: text }));
  }
  function admitted(event: Admission) {
    setActive((old) =>
      old?.key === active?.key && old
        ? { ...old, id: event.conversation_id, waiting: true }
        : old,
    );
    setDrafts((old) => {
      const copy = { ...old };
      delete copy[key];
      delete copy[event.conversation_id];
      return copy;
    });
    void refresh();
  }
  async function sync(event: Admission, signal: AbortSignal) {
    const id = event.conversation_id;
    try {
      const detail = await api.read(id, signal);
      if (signal.aborted) return;
      const saved = detail.turns[event.ordinal];
      if (
        !saved ||
        saved.id !== event.turn_id ||
        saved.research_request_id !== event.research_request_id
      )
        throw new Error("Chat changed");
      setActive((old) =>
        old?.id === id
          ? { ...old, title: detail.title, turns: detail.turns, waiting: false }
          : old,
      );
      void refresh();
    } catch {
      if (!signal.aborted)
        setError(
          "Chat history could not be refreshed. Reopen this chat before sending another question.",
        );
    }
  }
  function purge() {
    list.current?.abort();
    read.current?.abort();
    setDrafts({});
    setRows([]);
    setCursor(null);
    switchTo(blank());
    void refresh();
  }
  return {
    active,
    local: Object.entries(drafts).filter(
      ([id, text]) => id.startsWith("draft-") && id !== key && text.trim(),
    ),
    resume: (draftId: string) =>
      switchTo({ key: draftId, title: "New chat", turns: [] }),
    rows: rows.map((r) => ({ ...r, group: period(r.last_activity_at) })),
    cursor,
    loading,
    writing,
    error,
    listError,
    refresh,
    open,
    create,
    change,
    incognito: () =>
      switchTo({
        key: "incognito",
        title: "Incognito chat",
        incognito: true,
        turns: [],
      }),
    purge,
    question: active.incognito ? privateDraft : (drafts[key] ?? ""),
    draft,
    admitted,
    sync,
  };
}
export type Conversations = ReturnType<typeof useConversations>;
