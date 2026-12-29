import { archiveCopy } from "./copy.ts";

/** Name a PDF page, and say if software read the passage from an image on it. */
export function pageLocation(label: string, page: number, kind: string) {
  const place = `${label} ${page}`;
  return kind === "PDF_IMAGE_REGION"
    ? `${place} · ${archiveCopy.imageEvidence.label}`
    : place;
}
