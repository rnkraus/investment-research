export function IncognitoButton({
  active,
  disabled,
  onClick,
}: {
  active: boolean;
  disabled?: boolean;
  onClick: () => void;
}) {
  const label = active ? "Leave incognito chat" : "Start incognito chat";
  return (
    <button
      type="button"
      title={label}
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
      className={`inline-grid size-10 shrink-0 place-items-center rounded-xl border focus-visible:outline-2 focus-visible:outline-accent disabled:opacity-50 ${active ? "border-accent bg-accent-tint text-accent" : "border-line text-muted hover:bg-surface-raised hover:text-ink"}`}
    >
      <svg
        aria-hidden="true"
        width="23"
        height="23"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path
          d="M5 10 7.3 4a1 1 0 0 1 1.2-.6L12 4.5l3.5-1.1a1 1 0 0 1 1.2.6L19 10Z"
          fill="currentColor"
        />
        <path d="M2 11h20M10 17q2-2 4 0" />
        <circle cx="6.5" cy="17.5" r="3.5" />
        <circle cx="17.5" cy="17.5" r="3.5" />
      </svg>
    </button>
  );
}
