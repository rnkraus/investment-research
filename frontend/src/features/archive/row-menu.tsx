export interface RowAction {
  readonly label: string;
  readonly danger?: boolean;
  readonly onSelect: () => void;
}

/** The subtle three-dot menu shared by chat and document rows. */
export function RowMenu({
  label,
  actions,
  pinned,
}: {
  label: string;
  actions: readonly RowAction[];
  /** Keep the trigger visible on wide screens, as for the open row. */
  pinned: boolean;
}) {
  return (
    <details
      className="relative mr-1"
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget))
          e.currentTarget.open = false;
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          e.currentTarget.open = false;
          e.currentTarget.querySelector("summary")?.focus();
        }
      }}
    >
      <summary
        aria-label={label}
        className={`grid size-7 cursor-pointer list-none place-items-center rounded text-subtle hover:text-ink focus:opacity-100 group-hover:opacity-100 group-focus-within:opacity-100 ${pinned ? "" : "lg:opacity-0"}`}
      >
        •••
      </summary>
      <div className="absolute right-0 z-10 mt-1 grid w-max min-w-36 rounded-xl border border-line-strong bg-surface p-1 shadow-xl">
        {actions.map((action) => (
          <button
            key={action.label}
            type="button"
            onMouseDown={(e) => e.preventDefault()}
            className={`rounded-lg px-3 py-2 text-left text-sm hover:bg-surface-raised ${action.danger ? "text-danger" : "text-ink"}`}
            onClick={(e) => {
              e.currentTarget.closest("details")!.open = false;
              action.onSelect();
            }}
          >
            {action.label}
          </button>
        ))}
      </div>
    </details>
  );
}
