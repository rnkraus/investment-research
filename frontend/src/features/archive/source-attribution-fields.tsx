import { useId } from "react";

import { archiveCopy } from "./copy";
import type { SourceAttribution } from "./source-attribution";

export function SourceAttributionFields({
  initial,
}: {
  readonly initial?: SourceAttribution;
}) {
  const inputId = useId();
  return (
    <>
      {[
        {
          name: "author_name",
          label: archiveCopy.upload.authorLabel,
          maxLength: 200,
          defaultValue: initial?.author_name,
        },
        {
          name: "username",
          label: archiveCopy.upload.usernameLabel,
          pattern: "@?[A-Za-z0-9_]{1,15}",
          title:
            "Use 1–15 letters, numbers, or underscores, with an optional @.",
          placeholder: archiveCopy.upload.usernamePlaceholder,
          defaultValue: initial?.username,
        },
      ].map(
        ({
          name,
          label,
          maxLength,
          pattern,
          placeholder,
          defaultValue,
          title,
        }) => {
          const id = `${inputId}-${name}`;
          return (
            <div key={name}>
              <label className="text-sm font-semibold text-ink" htmlFor={id}>
                {label}
              </label>
              <input
                className="mt-2 block w-full rounded-xl border border-line-strong bg-surface px-4 py-3 text-sm text-ink shadow-xs outline-none placeholder:text-subtle focus:border-accent-deep focus:ring-3 focus:ring-accent-tint"
                id={id}
                name={name}
                maxLength={maxLength}
                pattern={pattern}
                placeholder={placeholder}
                defaultValue={defaultValue ?? ""}
                title={title}
                type="text"
              />
            </div>
          );
        },
      )}
    </>
  );
}
