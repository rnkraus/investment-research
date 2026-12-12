import { type ApiErrorCode } from "./contracts.ts";
import {
  isRecord,
  isUuid,
  isNonEmptyString,
  isErrorCode,
} from "./response-guards.ts";

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code?: ApiErrorCode;
  readonly requestId?: string;

  constructor(
    message: string,
    options: {
      readonly status: number;
      readonly code?: ApiErrorCode;
      readonly requestId?: string;
    },
  ) {
    super(message);
    this.name = "ApiRequestError";
    this.status = options.status;
    this.code = options.code;
    this.requestId = options.requestId;
  }
}

export class ApiProtocolError extends Error {
  constructor(message = "The API returned an invalid response.") {
    super(message);
    this.name = "ApiProtocolError";
  }
}

export class ApiTransportError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ApiTransportError";
  }
}

export type FetchImplementation = typeof fetch;

type JsonGuard<T> = (value: unknown) => value is T;

const API_PATH_PREFIX = "/api/v1/";
const SOURCE_PATH_PREFIX = "/sources/";
const SAFE_API_BASE = "http://local.invalid";

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    throw new ApiProtocolError();
  }
}

export async function requestError(
  response: Response,
  fallbackMessage = `The request could not be completed (HTTP ${response.status}).`,
): Promise<ApiRequestError> {
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    payload = undefined;
  }

  const headerRequestId = response.headers.get("x-request-id");
  const safeHeaderRequestId = isUuid(headerRequestId)
    ? headerRequestId
    : undefined;

  if (isRecord(payload) && isRecord(payload.error)) {
    const code = isErrorCode(payload.error.code)
      ? payload.error.code
      : undefined;
    const message =
      code !== undefined && isNonEmptyString(payload.error.message)
        ? payload.error.message
        : fallbackMessage;
    const requestId = isUuid(payload.error.request_id)
      ? payload.error.request_id
      : safeHeaderRequestId;
    return new ApiRequestError(message, {
      status: response.status,
      code,
      requestId,
    });
  }

  return new ApiRequestError(fallbackMessage, {
    status: response.status,
    requestId: safeHeaderRequestId,
  });
}

const DEFAULT_TIMEOUT_MS = 30_000;
export const EXTENDED_TIMEOUT_MS = 120_000;

export async function withRequestTimeout<T>(
  caller: AbortSignal | null | undefined,
  timeoutMs: number,
  run: (signal: AbortSignal) => Promise<T>,
  message = "The request timed out. Check the current status before retrying.",
): Promise<T> {
  const timeout = AbortSignal.timeout(timeoutMs);
  const signal = caller ? AbortSignal.any([caller, timeout]) : timeout;
  try {
    return await run(signal);
  } catch (error) {
    // Reading a body can turn a cancellation into a parsing or HTTP error.
    caller?.throwIfAborted();
    if (timeout.aborted) throw new ApiTransportError(message);
    throw error;
  }
}

export function requestJson<T>(
  fetchImplementation: FetchImplementation,
  path: string,
  guard: JsonGuard<T>,
  init?: RequestInit,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  timeoutMessage?: string,
): Promise<T> {
  return withRequestTimeout(
    init?.signal,
    timeoutMs,
    async (signal) => {
      const response = await fetchImplementation(path, { ...init, signal });
      if (!response.ok) {
        throw await requestError(response);
      }
      const payload = await readJson(response);
      if (!guard(payload)) {
        throw new ApiProtocolError();
      }
      return payload;
    },
    timeoutMessage,
  );
}

export function requireLocalApiPath(value: string): string {
  if (!value.startsWith(API_PATH_PREFIX) || value.includes("\\")) {
    throw new ApiProtocolError("The API returned an unsafe local path.");
  }

  const parsed = new URL(value, SAFE_API_BASE);
  if (
    parsed.origin !== SAFE_API_BASE ||
    !parsed.pathname.startsWith(API_PATH_PREFIX)
  ) {
    throw new ApiProtocolError("The API returned an unsafe local path.");
  }
  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}

export function requireLocalSourcePath(value: string): string {
  if (!value.startsWith(SOURCE_PATH_PREFIX) || value.includes("\\")) {
    throw new ApiProtocolError("The API returned an unsafe source path.");
  }

  const parsed = new URL(value, SAFE_API_BASE);
  const evidenceSpanId = parsed.pathname.slice(SOURCE_PATH_PREFIX.length);
  if (
    parsed.origin !== SAFE_API_BASE ||
    parsed.search ||
    parsed.hash ||
    value !== parsed.pathname ||
    parsed.pathname !== `${SOURCE_PATH_PREFIX}${evidenceSpanId}` ||
    !isUuid(evidenceSpanId)
  ) {
    throw new ApiProtocolError("The API returned an unsafe source path.");
  }
  return parsed.pathname;
}
