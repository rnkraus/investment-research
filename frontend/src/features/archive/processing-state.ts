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
  const controller = new AbortController();
  const { signal } = controller;
  let checking = false;
  let timer = setTimeout(refresh, PROCESSING_POLL_INTERVAL_MS);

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
      const result = await readStatus(accepted.processing_status_url, signal);
      if (signal.aborted) return;
      if (
        result.processing_run_id !== accepted.processing_run_id ||
        result.document_version_id !== accepted.document_version_id
      ) {
        throw new Error(
          "Processing status does not match the accepted upload.",
        );
      }
      onResult(result);
      if (shouldPollProcessing(result.state)) {
        timer = setTimeout(refresh, PROCESSING_POLL_INTERVAL_MS);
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
