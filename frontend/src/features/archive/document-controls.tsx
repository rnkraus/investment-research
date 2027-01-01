import type { ReactNode } from "react";

const paths = {
  book: "M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1Zm0 0v14",
  refresh: "M3 11a9 9 0 0 1 15-6l3 3m0-5v5h-5m5 5a9 9 0 0 1-15 6l-3-3m0 5v-5h5",
  info: "M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Zm-10 4v-5m0-4v.2",
  details:
    "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Zm0 0v6h6M8 12h8m-8 4h6",
  versions: "m12 3 10 5-10 5L2 8Zm-10 9 10 5 10-5M2 16l10 5 10-5",
  attribution:
    "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21v-1a5 5 0 0 1 5-5h6a5 5 0 0 1 5 5v1",
  companies:
    "M2 21h20M4 21V4a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v17m0-12h5v12M8 7h3m-3 4h3m-3 4h3",
  chevron: "m6 9 6 6 6-6",
};

export function DocumentIcon({ name }: { name: keyof typeof paths }) {
  return (
    <svg
      aria-hidden="true"
      className="size-[1.125rem] shrink-0"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[name]} />
    </svg>
  );
}

export const documentRow =
  "flex min-h-14 w-full cursor-pointer list-none items-center gap-3 px-4 py-3 text-left text-sm font-semibold text-ink transition-colors hover:bg-surface-raised focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-accent sm:px-5 [&::-webkit-details-marker]:hidden";

export function DocumentRowLabel({
  icon,
  children,
}: {
  icon: "details" | "versions" | "attribution" | "companies";
  children: ReactNode;
}) {
  return (
    <>
      <span className="text-accent">
        <DocumentIcon name={icon} />
      </span>
      <span className="flex flex-1 flex-wrap items-center gap-x-3 gap-y-1">
        {children}
      </span>
      <span className="text-subtle motion-safe:transition-transform group-open/row:rotate-180 group-aria-expanded/row:rotate-180">
        <DocumentIcon name="chevron" />
      </span>
    </>
  );
}
