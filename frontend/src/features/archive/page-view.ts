import type { EvidencePageViewResult, PdfPageImage } from "@/lib/api/client";

const POLL_INTERVAL_MS = 1_500;
// A queued job expires after two minutes. Later images would surprise the reader.
const MAX_REQUESTS = 40;

/** Return a marked page, or undefined if the original PDF should stay. */
export async function waitForMarkedPage(
  request: () => Promise<EvidencePageViewResult>,
  page: number,
  signal: AbortSignal,
  intervalMs = POLL_INTERVAL_MS,
): Promise<PdfPageImage | undefined> {
  for (let attempt = 0; attempt < MAX_REQUESTS; attempt += 1) {
    if (attempt > 0) await pause(intervalMs, signal);
    if (signal.aborted) return undefined;
    const { state, image } = await request();
    if (state === "PENDING") continue;
    // An unmarked image helps less than the PDF, which can be searched and zoomed.
    return image?.passage === "LOCATED" && image.page === page
      ? image
      : undefined;
  }
  return undefined;
}

function pause(milliseconds: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) return resolve();
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, milliseconds);
    signal.addEventListener("abort", finish);
  });
}
