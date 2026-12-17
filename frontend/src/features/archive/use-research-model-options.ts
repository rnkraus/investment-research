"use client";

import { useEffect, useState } from "react";

import {
  apiClient,
  type ResearchModel,
  type ResearchModelOptions,
} from "@/lib/api/client";

import { availableModel } from "./research-request";

const INITIAL_MODEL: ResearchModel = "gpt-6-luna";

/** Load server model options and keep both model choices inside the offered set. */
export function useResearchModelOptions() {
  const [modelOptions, setModelOptions] = useState<ResearchModelOptions>();
  const [generationModel, setGenerationModel] =
    useState<ResearchModel>(INITIAL_MODEL);
  const [supportModel, setSupportModel] =
    useState<ResearchModel>(INITIAL_MODEL);
  const [isLoading, setIsLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [requestId, setRequestId] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void apiClient
      .getResearchModelOptions(controller.signal)
      .then((options) => {
        if (controller.signal.aborted) {
          return;
        }
        setModelOptions(options);
        setGenerationModel((current) =>
          availableModel(current, options.generation_models),
        );
        setSupportModel((current) =>
          availableModel(current, options.support_models),
        );
        setIsLoading(false);
      })
      .catch(() => {
        if (controller.signal.aborted) {
          return;
        }
        setFailed(true);
        setIsLoading(false);
      });
    return () => controller.abort();
  }, [requestId]);

  /** Reload in the background, for example to show updated Luna quota usage. */
  function refresh() {
    setRequestId((current) => current + 1);
  }

  /** Clear a failed load and request the options again. */
  function retry() {
    setModelOptions(undefined);
    setFailed(false);
    setIsLoading(true);
    setRequestId((current) => current + 1);
  }

  return {
    modelOptions,
    generationModel,
    setGenerationModel,
    supportModel,
    setSupportModel,
    isLoading,
    failed,
    refresh,
    retry,
  };
}
