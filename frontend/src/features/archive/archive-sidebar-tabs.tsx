import { type ReactNode, useId, useState } from "react";

const tabs = ["Documents", "Chats"] as const;

export function ArchiveSidebarTabs({
  children,
  chats,
  onChats,
}: {
  readonly onChats?: () => void;
  readonly children: ReactNode;
  readonly chats?: ReactNode;
}) {
  const id = useId();
  const [active, setActive] = useState<(typeof tabs)[number]>("Documents");
  return (
    <>
      <div
        role="tablist"
        aria-label="Archive sidebar"
        className="mx-4 mb-4 grid shrink-0 grid-cols-2 gap-1 rounded-xl bg-canvas p-1"
      >
        {tabs.map((tab) => (
          <button
            key={tab}
            type="button"
            role="tab"
            id={`${id}-${tab}`}
            aria-controls={`${id}-${tab}-panel`}
            aria-selected={active === tab}
            tabIndex={active === tab ? 0 : -1}
            onClick={() => {
              setActive(tab);
              if (tab === "Chats") onChats?.();
            }}
            onKeyDown={(event) => {
              const next =
                event.key === "Home"
                  ? "Documents"
                  : event.key === "End"
                    ? "Chats"
                    : event.key === "ArrowLeft" || event.key === "ArrowRight"
                      ? tab === "Documents"
                        ? "Chats"
                        : "Documents"
                      : null;
              if (!next) return;
              event.preventDefault();
              setActive(next);
              if (next === "Chats") onChats?.();
              document.getElementById(`${id}-${next}`)?.focus();
            }}
            className="rounded-lg py-2 text-sm font-medium text-subtle hover:text-ink focus-visible:outline-2 focus-visible:outline-accent aria-selected:bg-surface-raised aria-selected:text-accent"
          >
            {tab}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={`${id}-Documents-panel`}
        aria-labelledby={`${id}-Documents`}
        hidden={active !== "Documents"}
        className="flex min-h-0 flex-col hidden:hidden lg:flex-1"
      >
        {children}
      </div>
      <div
        role="tabpanel"
        id={`${id}-Chats-panel`}
        aria-labelledby={`${id}-Chats`}
        hidden={active !== "Chats"}
        tabIndex={0}
        className="min-h-0 overflow-y-auto overscroll-contain px-4 pb-5 lg:flex-1"
      >
        {chats ?? (
          <p className="py-6 text-center text-sm text-subtle">
            No saved chats yet.
          </p>
        )}
      </div>
    </>
  );
}
