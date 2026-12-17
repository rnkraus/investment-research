"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import { apiClient } from "@/lib/api/client";

import { archiveCopy } from "./copy";

type OriginalViewerState =
  | { readonly status: "LOADING" | "ERROR" }
  | { readonly status: "PDF"; readonly url: string }
  | { readonly status: "TEXT"; readonly text: string };

export function OriginalViewer({
  documentId,
  documentVersionId,
  page,
  embedded = false,
}: {
  readonly documentId: string;
  readonly documentVersionId: string;
  readonly embedded?: boolean;
  readonly page?: number;
}) {
  const [state, setState] = useState<OriginalViewerState>({
    status: "LOADING",
  });

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;

    async function loadOriginal() {
      setState({ status: "LOADING" });
      try {
        // The same authorized, integrity-checking endpoint serves both catalog and citation views.
        const original = await apiClient.openOriginal(
          documentId,
          documentVersionId,
          controller.signal,
        );
        if (controller.signal.aborted) {
          return;
        }
        if (original.kind === "PDF") {
          objectUrl = URL.createObjectURL(original.content);
          setState({
            status: "PDF",
            url: page === undefined ? objectUrl : `${objectUrl}#page=${page}`,
          });
        } else {
          setState({ status: "TEXT", text: original.content });
        }
      } catch {
        if (!controller.signal.aborted) {
          setState({ status: "ERROR" });
        }
      }
    }

    void loadOriginal();
    return () => {
      controller.abort();
      if (objectUrl !== undefined) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [documentId, documentVersionId, page]);

  const Container = embedded ? "div" : "main";
  return (
    <Container
      className={
        embedded ? undefined : "min-h-screen px-5 py-6 sm:px-8 lg:px-12"
      }
    >
      <div className="mx-auto max-w-6xl">
        {!embedded && (
          <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line pb-5">
            <div>
              <p className="text-xs font-bold tracking-[0.2em] text-accent uppercase">
                {archiveCopy.catalog.originalEyebrow}
              </p>
              <h1 className="mt-2 text-2xl font-semibold tracking-tight text-ink">
                {archiveCopy.catalog.originalHeading}
              </h1>
            </div>
            <Link
              href="/"
              className="text-sm font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
            >
              {archiveCopy.source.backToArchive}
            </Link>
          </header>
        )}
        <p className="mt-5 text-sm text-muted">
          {archiveCopy.catalog.originalNotice}
        </p>
        <section aria-live="polite" className="py-8">
          {state.status === "LOADING" ? (
            <p role="status">{archiveCopy.catalog.originalLoading}</p>
          ) : null}
          {state.status === "ERROR" ? (
            <p
              role="alert"
              className="rounded-2xl border border-danger-line bg-danger-tint p-5 text-sm text-danger"
            >
              {archiveCopy.catalog.originalUnavailable}
            </p>
          ) : null}
          {state.status === "PDF" ? (
            <div className="space-y-4">
              <h2 className="text-lg font-semibold text-ink">
                {archiveCopy.source.pdfHeading}
              </h2>
              <a
                href={state.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-block text-sm font-semibold text-accent underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-accent"
              >
                {archiveCopy.catalog.openPdf}
              </a>
              <iframe
                src={state.url}
                title={archiveCopy.source.pdfHeading}
                className="h-[72vh] w-full rounded-3xl border border-line-strong bg-surface"
              />
            </div>
          ) : null}
          {state.status === "TEXT" ? (
            <article className="rounded-3xl border border-line bg-surface p-6">
              <h2 className="text-lg font-semibold text-ink">
                {archiveCopy.source.textHeading}
              </h2>
              <pre className="mt-6 overflow-x-auto rounded-2xl bg-canvas p-5 font-mono text-sm leading-7 whitespace-pre-wrap text-ink">
                {state.text}
              </pre>
            </article>
          ) : null}
        </section>
      </div>
    </Container>
  );
}
