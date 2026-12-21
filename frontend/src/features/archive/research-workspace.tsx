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
    const trigger = addSourceButton.current;
    if (trigger?.getClientRects().length) trigger.focus();
    else document.getElementById("workspace-content")?.focus();
  }

  return (
    <div className="flex h-dvh flex-col overflow-hidden">
      <a
        className="sr-only focus:not-sr-only focus:absolute focus:z-20 focus:block focus:rounded-lg focus:bg-surface focus:p-3 focus:text-accent"
        href="#workspace-content"
      >
        {archiveCopy.workspace.skipToResearch}
      </a>
      <ArchiveResearch
        closeImport={closeImport}
        isImportOpen={isImportOpen}
        importPanel={
          <div
            className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-4"
            ref={importPanel}
            hidden={!isImportOpen}
            id={importPanelId}
            tabIndex={-1}
          >
            <DocumentWorkflow
              isOpen={isImportOpen}
              onArchiveChanged={refreshArchive}
              onClose={closeImport}
            />
          </div>
        }
        header={
          <header className="grid shrink-0 gap-4 p-4">
            <div className="flex items-center gap-2 pr-9">
              <span
                aria-hidden="true"
                className="grid size-8 shrink-0 place-items-center rounded-xl border border-accent-deep bg-accent-tint text-sm font-bold text-accent"
              >
                IR
              </span>
              <div>
                <h1 className="text-sm font-semibold tracking-tight text-ink">
                  {productCopy.name}
                </h1>
                <p className="mt-0.5 text-xs text-subtle">
                  {archiveCopy.workspaceLabel}
                </p>
              </div>
            </div>
          </header>
        }
        newDocument={
          <div className="shrink-0 px-4 pb-4">
            <button
              ref={addSourceButton}
              aria-controls={importPanelId}
              aria-expanded={isImportOpen}
              className="w-full rounded-xl bg-accent-solid px-4 py-2.5 text-sm font-semibold text-on-accent hover:bg-accent-solid-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              onClick={() => {
                if (isImportOpen) {
                  closeImport();
                } else {
                  const drawer = addSourceButton.current?.closest("dialog");
                  if (drawer?.matches(":modal")) drawer.close();
                  setIsImportOpen(true);
                }
              }}
              type="button"
            >
              <span aria-hidden="true">＋ </span>
              {archiveCopy.workspace.addSource}
            </button>
          </div>
        }
        footer={
          <div className="space-y-2 pt-6 text-xs leading-5 text-subtle">
            <p>
              {archiveCopy.localOnly} · {productCopy.description}
            </p>
            <p>{archiveCopy.safetyNote}</p>
          </div>
        }
        refreshKey={String(archiveRevision)}
      />
    </div>
  );
}
