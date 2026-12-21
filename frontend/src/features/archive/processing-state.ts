import type { DocumentAccepted, ProcessingRunResult } from "@/lib/api/client";

const PROCESSING_POLL_INTERVAL_MS = 2_000;

type ProcessingState = ProcessingRunResult["state"];

export function shouldPollProcessing(
  state: ProcessingState | undefined,
): boolean {
  return state !== "SEARCHABLE" && state !== "FAILED";
}

export function canResearchProcessingRun(
  state: ProcessingState | undefined,
): boolean {
  return state === "SEARCHABLE";
}

export function monitorProcessingRun(
  accepted: DocumentAccepted,
  readStatus: (
    url: string,
    signal: AbortSignal,
  ) => Promise<ProcessingRunResult>,
  onResult: (result: ProcessingRunResult) => void,
  onError: (error: unknown) => void,
  onChecking: (checking: boolean) => void,
) {
  return monitorStatus(
    (signal) => readStatus(accepted.processing_status_url, signal),
    (result) =>
      shouldPollProcessing(result.state) ? PROCESSING_POLL_INTERVAL_MS : null,
    (result) => {
      if (
        result.processing_run_id !== accepted.processing_run_id ||
        result.document_version_id !== accepted.document_version_id
      ) {
        throw new Error(
          "Processing status does not match the accepted upload.",
        );
      }
      onResult(result);
    },
    onError,
    onChecking,
    PROCESSING_POLL_INTERVAL_MS,
  );
}

// Schedule the next read only after the previous one has settled. Manual
// refreshes share the same in-flight guard and cancellation boundary.
export function monitorStatus<T>(
  read: (signal: AbortSignal) => Promise<T>,
  nextDelay: (result: T) => number | null,
  onResult: (result: T) => void,
  onError: (error: unknown) => void,
  onChecking: (checking: boolean) => void,
  initialDelay = 0,
) {
  const controller = new AbortController();
  const { signal } = controller;
  let checking = false;
  let timer = setTimeout(refresh, initialDelay);

  function stop() {
    clearTimeout(timer);
    controller.abort();
  }

  async function refresh() {
    if (signal.aborted || checking) return;
    clearTimeout(timer);
    checking = true;
    onChecking(true);
    try {
      const result = await read(signal);
      if (signal.aborted) return;
      onResult(result);
      const delay = nextDelay(result);
      if (!signal.aborted && delay !== null) {
        timer = setTimeout(refresh, delay);
      }
    } catch (error) {
      if (!signal.aborted) onError(error);
    } finally {
      checking = false;
      if (!signal.aborted) onChecking(false);
    }
  }

  return { refresh, stop };
}
