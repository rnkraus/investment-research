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
    <form className="mt-3 space-y-2" onSubmit={(event) => void save(event)}>
      <label className="grid gap-1 font-semibold text-slate-700">
        {copy.label}
        <select
          className="rounded-lg border border-slate-300 bg-white px-2 py-1.5 font-normal"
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
        className="rounded-lg border border-slate-300 px-2 py-1.5 font-semibold text-teal-700 disabled:opacity-50"
        type="submit"
        disabled={!canSave || status === "saving"}
      >
        {status === "saving"
          ? archiveCopy.catalog.savingSourceAttribution
          : copy.save}
      </button>
      {status === "saved" && <p role="status">{copy.saved}</p>}
      {status === "failed" && (
        <p role="alert" className="text-rose-700">
          {copy.failed}
        </p>
      )}
    </form>
  );
}
