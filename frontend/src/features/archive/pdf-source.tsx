"use client";

import { useEffect, useRef, useState } from "react";
import Image from "next/image";

import { apiClient, type PdfPageImage } from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { waitForMarkedPage } from "./page-view";

interface PdfSourceProps {
  readonly embedded: boolean;
  readonly evidenceSpanId: string;
  readonly exactText: string;
  readonly page: number;
  readonly viewerUrl: string;
}

/** Show the original PDF at once and the marked page if the server provides one. */
export function PdfSource({
  embedded,
  evidenceSpanId,
  exactText,
  page,
  viewerUrl,
}: PdfSourceProps) {
  const [image, setImage] = useState<PdfPageImage>();
  const [showMarked, setShowMarked] = useState(false);
  const pdf = useRef<HTMLIFrameElement>(null);

  useEffect(() => {
    const controller = new AbortController();
    waitForMarkedPage(
      () => apiClient.requestPageView(evidenceSpanId, controller.signal),
      page,
      controller.signal,
    )
      .then((marked) => {
        if (controller.signal.aborted || marked === undefined) return;
        setImage(marked);
        // Do not take the PDF away from someone who already works in it.
        setShowMarked(document.activeElement !== pdf.current);
      })
      .catch(() => {
        // The marked page is optional. The original PDF stays.
      });
    return () => controller.abort();
  }, [evidenceSpanId, page]);

  const height = embedded ? "h-[calc(100dvh-8rem)] min-h-96" : "h-[85vh]";
  const showImage = image !== undefined && showMarked;
  return (
    <div className="space-y-3">
      {image !== undefined && (
        <button
          className="text-sm font-semibold text-accent underline underline-offset-4 hover:text-accent-hover focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
          onClick={() => setShowMarked(!showMarked)}
          type="button"
        >
          {showMarked
            ? archiveCopy.source.showOriginalPdf
            : archiveCopy.source.showMarkedPage}
        </button>
      )}
      {showImage && (
        <MarkedPage
          exactText={embedded ? exactText : undefined}
          height={height}
          image={image}
        />
      )}
      <iframe
        className={`w-full rounded-xl border border-line-strong bg-surface ${height}`}
        hidden={showImage}
        ref={pdf}
        src={viewerUrl}
        title={`${archiveCopy.source.pdfHeading}, ${archiveCopy.source.pageLabel} ${page}`}
      />
    </div>
  );
}

function MarkedPage({
  exactText,
  height,
  image,
}: {
  readonly exactText?: string;
  readonly height: string;
  readonly image: PdfPageImage;
}) {
  const frame = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const element = frame.current;
    if (element === null) return;
    // Scroll inside the frame only, with some context above the passage.
    const top = Math.min(...image.regions.map((region) => region.top));
    element.scrollTop =
      top * element.scrollHeight - element.clientHeight * 0.25;
  }, [image]);

  return (
    <div
      aria-label={`${archiveCopy.source.markedPage}, ${archiveCopy.source.pageLabel} ${image.page}`}
      className={`relative w-full overflow-auto rounded-xl border border-line-strong bg-surface focus-visible:outline-2 focus-visible:outline-accent ${height}`}
      ref={frame}
      role="region"
      tabIndex={0}
    >
      <div className="relative">
        <Image
          alt={`${archiveCopy.source.pageLabel} ${image.page} ${archiveCopy.source.markedPageDescription}`}
          className="block h-auto w-full"
          height={image.height}
          src={`data:image/png;base64,${image.png_base64}`}
          unoptimized
          width={image.width}
        />
        {image.regions.map((region, index) => (
          <span
            aria-hidden="true"
            className="absolute bg-amber-300 mix-blend-multiply"
            data-testid="page-mark"
            key={index}
            style={{
              left: `${region.left * 100}%`,
              top: `${region.top * 100}%`,
              width: `${(region.right - region.left) * 100}%`,
              height: `${(region.bottom - region.top) * 100}%`,
            }}
          />
        ))}
      </div>
      {exactText !== undefined && (
        <p className="sr-only">
          {archiveCopy.source.markedPassage}: {exactText}
        </p>
      )}
    </div>
  );
}
