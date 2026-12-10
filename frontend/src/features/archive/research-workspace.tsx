"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";

import { productCopy } from "@/lib/product-copy";

import { ArchiveResearch } from "./archive-research";
import { archiveCopy } from "./copy";
import { DocumentWorkflow } from "./document-workflow";

export function ResearchWorkspace() {
  const importPanelId = useId();
  const importPanel = useRef<HTMLDivElement>(null);
  const addSourceButton = useRef<HTMLButtonElement>(null);
  const [isImportOpen, setIsImportOpen] = useState(false);
  const [archiveRevision, setArchiveRevision] = useState(0);
  const refreshArchive = useCallback(() => {
    setArchiveRevision((current) => current + 1);
  }, []);

  useEffect(() => {
    if (isImportOpen) {
      importPanel.current?.focus();
    }
  }, [isImportOpen]);

  function closeImport() {
    setIsImportOpen(false);
    addSourceButton.current?.focus();
  }

  return (
    <>
      <a
        className="sr-only focus:not-sr-only focus:mb-4 focus:block focus:rounded-lg focus:bg-surface focus:p-3 focus:text-accent"
        href="#workspace-content"
      >
        {archiveCopy.workspace.skipToResearch}
      </a>
      <header className="mb-6 flex flex-wrap items-center justify-between gap-4 border-b border-line pb-5">
        <div className="flex items-center gap-3">
          <span
            aria-hidden="true"
            className="grid size-10 shrink-0 place-items-center rounded-xl border border-accent-deep bg-accent-tint text-sm font-bold text-accent"
          >
            IR
          </span>
          <div>
            <h1 className="text-sm font-semibold tracking-tight text-ink sm:text-base">
              {productCopy.name}
            </h1>
            <p className="mt-0.5 text-xs text-subtle">
              {archiveCopy.workspaceLabel}
            </p>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <span className="hidden text-xs text-subtle sm:block">
            {archiveCopy.localOnly}
          </span>
          <button
            ref={addSourceButton}
            aria-controls={importPanelId}
            aria-expanded={isImportOpen}
            className="rounded-xl bg-accent-solid px-4 py-2.5 text-sm font-semibold text-on-accent hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
            onClick={() => {
              if (isImportOpen) {
                closeImport();
              } else {
                setIsImportOpen(true);
              }
            }}
            type="button"
          >
            {archiveCopy.workspace.addSource}
          </button>
        </div>
      </header>

      <div
        ref={importPanel}
        hidden={!isImportOpen}
        id={importPanelId}
        tabIndex={-1}
      >
        <DocumentWorkflow
          onArchiveChanged={refreshArchive}
          onClose={closeImport}
        />
      </div>

      <ArchiveResearch refreshKey={String(archiveRevision)} />
    </>
  );
}
