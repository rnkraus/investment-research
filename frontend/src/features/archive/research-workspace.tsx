"use client";

import Image from "next/image";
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
          <header className="@container flex shrink-0 items-center gap-2.5 pt-3 pr-13 pb-4 pl-3.5">
            <Image
              src="/icon.svg"
              alt=""
              width={36}
              height={36}
              className="shrink-0"
              unoptimized
            />
            <h1 className="text-sm leading-tight font-semibold tracking-tight text-ink @min-[13.5rem]:text-base @min-[15rem]:text-[17px]">
              {archiveCopy.workspaceLabel}
            </h1>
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
