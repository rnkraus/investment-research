"use client";

import { type FormEvent, useState } from "react";

import {
  apiClient,
  type DocumentCatalogEntry,
  type DocumentCategory,
  type DocumentCategoryResult,
} from "@/lib/api/client";

import { archiveCopy } from "./copy";

const copy = archiveCopy.documentCategory;

export function DocumentCategoryOptions() {
  return Object.entries(copy.labels).map(([category, label]) => (
    <option value={category} key={category}>
      {label}
    </option>
  ));
}

export function DocumentCategoryEditor({
  document,
  onSaved,
}: {
  readonly document: DocumentCatalogEntry;
  readonly onSaved: (result: DocumentCategoryResult) => void;
}) {
  const [category, setCategory] = useState(document.document_type);
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "failed">(
    "idle",
  );
  const canSave =
    category !== document.document_type && Object.hasOwn(copy.labels, category);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave || status === "saving") return;
    setStatus("saving");
    try {
      const result = await apiClient.replaceDocumentCategory(
        document.document_id,
        category as DocumentCategory,
      );
      setStatus("saved");
      onSaved(result);
    } catch {
      setStatus("failed");
    }
  }

  return (
    <form
      className="grid items-end gap-2.5 @sm:grid-cols-[minmax(0,1fr)_auto]"
      onSubmit={(event) => void save(event)}
    >
      <label className="grid min-w-0 gap-1.5 text-xs font-medium text-subtle">
        {copy.label}
        <select
          className="h-10 min-w-0 rounded-lg border border-line-strong bg-canvas px-3 text-sm font-normal text-ink focus-visible:outline-2 focus-visible:outline-accent"
          value={category}
          disabled={status === "saving"}
          onChange={(event) => {
            setCategory(event.target.value);
            setStatus("idle");
          }}
        >
          {!Object.hasOwn(copy.labels, document.document_type) && (
            <option value={document.document_type} disabled>
              {document.document_type}
            </option>
          )}
          <DocumentCategoryOptions />
        </select>
      </label>
      <button
        className="h-10 rounded-lg bg-accent-solid px-4 text-sm font-semibold text-on-accent enabled:hover:bg-accent-solid-hover disabled:bg-surface-raised disabled:text-subtle"
        type="submit"
        disabled={!canSave || status === "saving"}
      >
        {status === "saving"
          ? archiveCopy.catalog.savingSourceAttribution
          : copy.save}
      </button>
      {status === "saved" && (
        <p role="status" className="col-span-full text-success">
          {copy.saved}
        </p>
      )}
      {status === "failed" && (
        <p role="alert" className="col-span-full text-danger">
          {copy.failed}
        </p>
      )}
    </form>
  );
}
