import { apiClient, type CompanySummary } from "@/lib/api/client";

import { ArchiveScopePicker } from "./archive-scope-picker";

export function CompanyFilter({
  companies,
  disabled,
  onChange,
}: {
  readonly companies: readonly CompanySummary[];
  readonly disabled: boolean;
  readonly onChange: (company: readonly CompanySummary[]) => void;
}) {
  return (
    <ArchiveScopePicker
      selected={companies}
      disabled={disabled}
      onChange={onChange}
      search={apiClient.listCompanies}
      itemKey={(item) => item.company_id}
      itemLabel={(item) =>
        item.ticker ? `${item.name} (${item.ticker})` : item.name
      }
      terms={(item) => [item.name, item.ticker ?? ""]}
      title="Company"
      inputLabel="Find a company by name or ticker"
      placeholder="Company name or ticker"
      resultsName="companies"
      clearLabel="Clear company filter"
    />
  );
}
