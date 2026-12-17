"use client";

import { useId } from "react";

import type { ResearchModel } from "@/lib/api/client";

import { archiveCopy } from "./copy";
import { modelLabel } from "./research-request";

interface ModelSelectProps {
  readonly label: string;
  readonly hint: string;
  readonly models: readonly ResearchModel[];
  readonly value: ResearchModel;
  readonly onChange: (model: ResearchModel) => void;
}

function ModelSelect({
  label,
  hint,
  models,
  value,
  onChange,
}: ModelSelectProps) {
  const id = useId();
  return (
    <div className="min-w-0">
      <label className="block text-xs font-semibold text-muted" htmlFor={id}>
        {label}
      </label>
      <p className="sr-only" id={`${id}-hint`}>
        {hint}
      </p>
      <select
        aria-describedby={`${id}-hint`}
        className="mt-1 block w-full rounded-lg border border-line-strong bg-surface px-2 py-2 text-xs focus:border-accent-deep focus:outline-none focus:ring-3 focus:ring-accent-tint disabled:opacity-50"
        id={id}
        onChange={(event) => {
          const selected = models.find((model) => model === event.target.value);
          if (selected !== undefined) {
            onChange(selected);
          }
        }}
        value={value}
      >
        {models.map((model) => (
          <option key={model} value={model}>
            {modelLabel(model)}
          </option>
        ))}
      </select>
    </div>
  );
}

interface ResearchModelSettingsProps {
  readonly showSupport?: boolean;
  readonly disabled: boolean;
  readonly generationModels: readonly ResearchModel[];
  readonly supportModels: readonly ResearchModel[];
  readonly generationModel: ResearchModel;
  readonly supportModel: ResearchModel;
  readonly onGenerationModelChange: (model: ResearchModel) => void;
  readonly onSupportModelChange: (model: ResearchModel) => void;
}

export function ResearchModelSettings({
  showSupport = true,
  disabled,
  generationModels,
  supportModels,
  generationModel,
  supportModel,
  onGenerationModelChange,
  onSupportModelChange,
}: ResearchModelSettingsProps) {
  return (
    <fieldset
      className={
        showSupport
          ? "grid min-w-0 grow basis-64 max-w-sm grid-cols-2 gap-3"
          : "min-w-0 basis-36"
      }
      disabled={disabled}
    >
      <legend className="sr-only">
        {archiveCopy.research.modelSettingsLabel}
      </legend>
      <ModelSelect
        hint={archiveCopy.research.generationModelHint}
        label={archiveCopy.research.generationModelLabel}
        models={generationModels}
        onChange={onGenerationModelChange}
        value={generationModel}
      />
      {showSupport && (
        <ModelSelect
          hint={archiveCopy.research.supportModelHint}
          label={archiveCopy.research.supportModelLabel}
          models={supportModels}
          onChange={onSupportModelChange}
          value={supportModel}
        />
      )}
    </fieldset>
  );
}
