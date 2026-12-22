import { issuers, newGroup, type Draft, type Group } from "./sec-selection";

const field =
  "min-w-0 rounded-lg border border-line-strong bg-surface px-2 py-1.5 text-sm text-ink focus-visible:outline-2 focus-visible:outline-accent";
const label = (group: Group) =>
  group.ticker ? `${group.name} (${group.ticker})` : group.name;

export function SecCompanyGroups({
  items,
  onChange,
}: {
  readonly items: Draft;
  readonly onChange?: (items: Draft) => void;
}) {
  return (
    <section
      aria-label="Company groups"
      className="space-y-3 rounded-xl border border-line bg-surface p-3"
    >
      <h3 className="font-semibold text-ink">Company groups</h3>
      {issuers(items).map(({ company, group }) => {
        const { cik, listings, suggestions, saved_group } = company;
        const change = (next: Group | null) =>
          onChange?.(
            items.map((item) =>
              item.source.cik === cik ? { ...item, group: next } : item,
            ),
          );
        const tickers = [...new Set(listings.map((item) => item.ticker))];
        if (saved_group || !onChange)
          return (
            <p key={cik} className="break-words text-ink">
              {group && label(group)}{" "}
              <span className="text-xs text-muted">· CIK {cik}</span>
            </p>
          );
        return (
          <fieldset key={cik} className="min-w-0 space-y-2">
            <legend className="mb-1 break-words text-xs">
              {company.name} · CIK {cik}
            </legend>
            {suggestions.length > 0 && (
              <select
                aria-label={`Company group for ${company.name}`}
                className={field + " w-full"}
                value={group ? (group.company_id ?? "new") : ""}
                onChange={(event) =>
                  change(
                    event.target.value === "new"
                      ? newGroup(company)
                      : (suggestions.find(
                          (g) => g.company_id === event.target.value,
                        ) ?? null),
                  )
                }
              >
                <option value="" disabled>
                  Choose a company group
                </option>
                {suggestions.map((g) => (
                  <option key={g.company_id} value={g.company_id!}>
                    {label(g)}
                  </option>
                ))}
                <option value="new">Create a new group</option>
              </select>
            )}
            {group?.company_id === null && (
              <div className="flex items-center gap-2">
                <input
                  aria-label={`New group name for ${company.name}`}
                  className={field + " flex-1"}
                  maxLength={200}
                  value={group.name}
                  onChange={(event) =>
                    change({ ...group, name: event.target.value })
                  }
                />
                {tickers.length > 1 ? (
                  <select
                    aria-label={`Ticker for ${company.name}`}
                    className={field}
                    value={group.ticker ?? ""}
                    onChange={(event) =>
                      change({ ...group, ticker: event.target.value })
                    }
                  >
                    {tickers.map((t) => (
                      <option key={t} value={t}>
                        {t}
                      </option>
                    ))}
                  </select>
                ) : (
                  <span className="font-semibold text-ink">{group.ticker}</span>
                )}
              </div>
            )}
            <p className="text-xs">
              {!group
                ? "Several groups match. Select one to continue."
                : group.company_id
                  ? "Confirm import to remember this group for future filings."
                  : "Confirm import to create this group and use it for future filings."}
            </p>
          </fieldset>
        );
      })}
    </section>
  );
}
