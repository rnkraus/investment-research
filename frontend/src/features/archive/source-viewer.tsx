"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

import {
  ApiProtocolError,
  apiClient,
  requireLocalSourcePath,
} from "@/lib/api/client";

import { formatSourceAttribution } from "./source-attribution";

import { readSecSource, type VerifiedSecSource } from "./sec-source";
import { SecSourceView } from "./sec-source-view";
import { archiveCopy } from "./copy";
import { PdfSource } from "./pdf-source";
import { type VerifiedTextAnchor, verifyTextAnchor } from "./source-anchor";

interface SourceViewerProps {
  readonly evidenceSpanId: string;
  readonly embedded?: boolean;
  readonly secSource?: string;
}

type SourceViewerState =
  | { readonly status: "LOADING" }
  | { readonly status: "ERROR" }
  | { readonly status: "SEC"; readonly view: VerifiedSecSource }
  | {
      readonly status: "PDF";
      readonly attribution?: string;
      readonly exactText: string;
      readonly page: number;
      readonly readFromImage: boolean;
      readonly viewerUrl: string;
    }
  | {
      readonly status: "TEXT";
      readonly attribution?: string;
      readonly anchor: VerifiedTextAnchor;
      readonly startCharacter: number;
      readonly endCharacter: number;
    };

export function SourceViewer({
  evidenceSpanId,
  embedded = false,
  secSource,
}: SourceViewerProps) {
  const [state, setState] = useState<SourceViewerState>({ status: "LOADING" });

  useEffect(() => {
    const controller = new AbortController();
    let objectUrl: string | undefined;

    async function loadSource() {
      setState({ status: "LOADING" });
      try {
        if (secSource !== undefined) {
          const view = await readSecSource(
            secSource,
            evidenceSpanId,
            controller.signal,
          );
          if (!controller.signal.aborted) setState({ status: "SEC", view });
          return;
        }
        const source = await apiClient.resolveEvidenceSpan(
          evidenceSpanId,
          controller.signal,
        );
        const sourcePath = requireLocalSourcePath(source.viewer_url);
        if (sourcePath !== `/sources/${evidenceSpanId}`) {
          throw new ApiProtocolError("The citation source does not match.");
        }

        if (source.locator.kind === "HTML_BLOCK") {
          throw new ApiProtocolError(
            "This citation requires a scoped SEC source.",
          );
        }

        const original = await apiClient.openOriginal(
          source.document_id,
          source.document_version_id,
          controller.signal,
        );
        if (controller.signal.aborted) {
          return;
        }

        const attribution = formatSourceAttribution(source);
        if (
          source.locator.kind === "PDF_PAGE" ||
          source.locator.kind === "PDF_IMAGE_REGION"
        ) {
          if (original.kind !== "PDF") {
            throw new ApiProtocolError("The source media type does not match.");
          }
          objectUrl = URL.createObjectURL(original.content);
          setState({
            status: "PDF",
            attribution,
            exactText: source.exact_text,
            page: source.locator.page,
            readFromImage: source.locator.kind === "PDF_IMAGE_REGION",
            // Fill the width and hide the thumbnails, so the text is as large as possible.
            viewerUrl: `${objectUrl}#page=${source.locator.page}&view=FitH&navpanes=0`,
          });
          return;
        }

        if (original.kind !== "TEXT") {
          throw new ApiProtocolError("The source media type does not match.");
        }
        const anchor = await verifyTextAnchor({
          original: original.content,
          startCharacter: source.locator.start_character,
          endCharacter: source.locator.end_character,
          exactText: source.exact_text,
          textSha256: source.text_sha256,
        });
        if (!controller.signal.aborted) {
          setState({
            status: "TEXT",
            attribution,
            anchor,
            startCharacter: source.locator.start_character,
            endCharacter: source.locator.end_character,
          });
        }
      } catch {
        if (!controller.signal.aborted) {
          setState({ status: "ERROR" });
        }
      }
    }

    void loadSource();
    return () => {
      controller.abort();
      if (objectUrl !== undefined) {
        URL.revokeObjectURL(objectUrl);
      }
    };
  }, [evidenceSpanId, secSource]);

  const Container = embedded ? "div" : "main";

  return (
    <Container
      className={
        embedded ? undefined : "min-h-screen px-5 py-6 sm:px-8 lg:px-12"
      }
    >
      <div className={embedded ? undefined : "mx-auto max-w-7xl"}>
        {!embedded && (
          <header className="flex flex-wrap items-center justify-between gap-4 border-b border-line pb-5">
            <div>
              <p className="text-xs font-bold tracking-[0.2em] text-accent uppercase">
                {archiveCopy.source.eyebrow}
              </p>
              <h1 className="mt-2 text-2xl font-semibold tracking-tight text-ink sm:text-3xl">
                {secSource ? "SEC filing excerpt" : archiveCopy.source.heading}
              </h1>
            </div>
            <Link
              className="text-sm font-semibold text-accent underline decoration-accent-deep underline-offset-4 hover:text-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
              href="/"
            >
              {archiveCopy.source.backToArchive}
            </Link>
          </header>
        )}

        <section aria-live="polite" className={embedded ? "py-3" : "py-8"}>
          {state.status === "LOADING" ? (
            <p className="rounded-2xl border border-info-line bg-info-tint p-5 text-sm text-info">
              {archiveCopy.source.loading}
            </p>
          ) : null}

          {state.status === "ERROR" ? (
            <p
              className="rounded-2xl border border-danger-line bg-danger-tint p-5 text-sm text-danger"
              role="alert"
            >
              {archiveCopy.source.unavailable}
            </p>
          ) : null}

          {state.status === "SEC" && (
            <SecSourceView view={state.view} embedded={embedded} />
          )}
          {state.status === "PDF" ? (
            <div className="space-y-4">
              {!embedded && (
                <article className="rounded-xl border border-line bg-canvas p-6">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <h2 className="text-lg font-semibold text-ink">
                      {archiveCopy.source.pdfHeading}
                    </h2>
                    <span
                      className="rounded-full bg-accent-tint px-3 py-1 text-xs font-bold text-accent"
                      data-pdf-page={state.page}
                    >
                      {archiveCopy.source.pageLabel} {state.page}
                    </span>
                  </div>
                  {state.attribution && (
                    <p className="mt-2 text-sm text-muted">
                      {state.attribution}
                    </p>
                  )}
                  <p className="mt-5 text-xs font-bold tracking-wide text-subtle uppercase">
                    {archiveCopy.source.exactEvidence}
                  </p>
                  <blockquote className="mt-2 border-l-2 border-accent-deep pl-4 text-base leading-7 wrap-anywhere text-muted">
                    {state.exactText}
                  </blockquote>
                </article>
              )}
              {state.readFromImage && (
                <div className="rounded-xl border border-warning-line bg-warning-tint p-4 text-sm leading-6 text-warning">
                  <p>
                    <strong>{archiveCopy.imageEvidence.label}.</strong>{" "}
                    {archiveCopy.imageEvidence.note}
                  </p>
                  {embedded && (
                    <blockquote className="mt-2 border-l-2 border-warning-line pl-3 wrap-anywhere">
                      {state.exactText}
                    </blockquote>
                  )}
                </div>
              )}
              <PdfSource
                embedded={embedded}
                evidenceSpanId={evidenceSpanId}
                exactText={state.exactText}
                page={state.page}
                viewerUrl={state.viewerUrl}
              />
            </div>
          ) : null}

          {state.status === "TEXT" ? (
            <article
              className={`rounded-xl border border-line bg-canvas ${embedded ? "p-4" : "p-6 sm:p-8"}`}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <h2 className="text-lg font-semibold text-ink">
                  {archiveCopy.source.textHeading}
                </h2>
                <span className="rounded-full bg-accent-tint px-3 py-1 text-xs font-bold text-accent">
                  {archiveCopy.source.textRangeLabel} {state.startCharacter + 1}
                  {"–"}
                  {state.endCharacter}
                </span>
              </div>
              {state.attribution && (
                <p className="mt-2 text-sm text-muted">{state.attribution}</p>
              )}
              <pre className="mt-6 overflow-x-auto rounded-2xl bg-canvas p-5 font-mono text-base leading-8 whitespace-pre-wrap text-ink">
                {state.anchor.before}
                <mark
                  className="rounded-sm bg-amber-300 px-0.5 text-slate-950"
                  data-testid="source-highlight"
                >
                  {state.anchor.exact}
                </mark>
                {state.anchor.after}
              </pre>
            </article>
          ) : null}
        </section>
      </div>
    </Container>
  );
}
