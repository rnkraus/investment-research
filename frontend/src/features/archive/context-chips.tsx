export interface ContextChip {
  key: string;
  label: string;
  remove: () => void;
}

export function ContextChips({
  chips,
  disabled,
  reset,
}: {
  chips: readonly ContextChip[];
  disabled: boolean;
  reset: () => void;
}) {
  if (!chips.length) return null;
  return (
    <fieldset
      disabled={disabled}
      className="mb-2 flex min-w-0 flex-wrap items-center gap-1.5 text-xs"
    >
      <legend className="sr-only">Active research filters</legend>
      {chips.map((chip) => (
        <button
          type="button"
          className="flex min-w-0 max-w-56 items-center gap-2 rounded-full bg-accent-tint px-2.5 py-1 text-accent hover:underline disabled:opacity-50"
          key={chip.key}
          aria-label={"Remove filter: " + chip.label}
          title={chip.label}
          onClick={chip.remove}
        >
          <span className="truncate">{chip.label}</span>
          <span aria-hidden="true">×</span>
        </button>
      ))}
      <button
        type="button"
        className="ml-auto py-1 text-subtle hover:text-accent"
        onClick={reset}
      >
        Reset context
      </button>
    </fieldset>
  );
}
