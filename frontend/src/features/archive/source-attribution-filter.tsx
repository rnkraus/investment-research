import { apiClient, type SourceAttributionChoice } from "@/lib/api/client";

import { ArchiveScopePicker } from "./archive-scope-picker";

export function SourceAttributionFilter({
  selected,
  disabled,
  onChange,
}: {
  readonly selected: readonly SourceAttributionChoice[];
  readonly disabled: boolean;
  readonly onChange: (choice: readonly SourceAttributionChoice[]) => void;
}) {
  return (
    <ArchiveScopePicker
      selected={selected}
      disabled={disabled}
      onChange={onChange}
      search={apiClient.findSourceAttributions}
      itemKey={(item) => `${item.kind}:${item.value.toLowerCase()}`}
      itemLabel={(item) => item.value}
      terms={(item) => [item.value]}
      title="Author / Username"
      inputLabel="Author or username"
      placeholder="Name or @username"
      maxLength={200}
      resultsName="authors or usernames"
      clearLabel="Clear attribution filter"
    />
  );
}
