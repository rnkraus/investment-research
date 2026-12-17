import { useEffect, useRef, useState } from "react";
import type { DocumentCatalogEntry } from "@/lib/api/client";
import type { Turn } from "@/lib/api/conversations";
import { archiveCopy } from "./copy";
import { readCitationSource, ResearchEvidence } from "./research-evidence";
import {
  hasMissingCitations,
  resolveMissingCitations,
  type ResearchSession,
} from "./research-session";

/** Resolve visible historical answers independently of the live research stream. */
export function HistoryEvidence({
  initial,
  documents = [],
  warnings,
}: {
  initial: ResearchSession;
  documents?: readonly DocumentCatalogEntry[];
  warnings?: NonNullable<Turn["answer"]>["support_warnings"];
}) {
  const panel = useRef<HTMLDivElement>(null);
  const [session, setSession] = useState(initial);
  const [pending, setPending] = useState(() => hasMissingCitations(initial));
  const missing = hasMissingCitations(session);

  useEffect(() => {
    const target = panel.current;
    if (!target || !pending) return;
    const controller = new AbortController();
    const observer = new IntersectionObserver((entries) => {
      if (!entries.some((entry) => entry.isIntersecting)) return;
      observer.disconnect();
      // Publish all groups together so their numbering stays stable while reading.
      let resolved = session;
      void resolveMissingCitations(
        session,
        readCitationSource,
        controller.signal,
        (updated) => {
          resolved = updated;
        },
      ).then(() => {
        if (controller.signal.aborted) return;
        setSession(resolved);
        setPending(false);
      });
    });
    observer.observe(target);
    return () => {
      observer.disconnect();
      controller.abort();
    };
  }, [pending, session]);

  return (
    <div ref={panel}>
      <ResearchEvidence
        session={session}
        documents={documents}
        isBusy={pending}
        savedWarnings={warnings}
      >
        {missing && !pending && (
          <button
            type="button"
            className="mt-3 text-sm font-semibold text-accent underline"
            onClick={() => setPending(true)}
          >
            {archiveCopy.citation.retryMissing}
          </button>
        )}
      </ResearchEvidence>
    </div>
  );
}
