import { useEffect, useState } from 'react';

export const MODEL_OPTIONS = [
  { id: 'qwen4', label: 'Qwen4', hint: 'Fast · MoE' },
  { id: 'qwen27b', label: 'Qwen 27B', hint: 'Dense' },
] as const;

export type ModelId = (typeof MODEL_OPTIONS)[number]['id'];
export const DEFAULT_MODEL: ModelId = 'qwen4';

export const isModelId = (v: unknown): v is ModelId =>
  MODEL_OPTIONS.some((m) => m.id === v);

const STORAGE_KEY = 'agent.modelId';

/** Owns the selected model and persists it across reloads. */
export function useModelSelection(initial: ModelId = DEFAULT_MODEL) {
  const [model, setModel] = useState<ModelId>(() => {
    try {
      const stored = window.localStorage.getItem(STORAGE_KEY);
      return isModelId(stored) ? stored : initial;
    } catch {
      return initial;
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, model);
    } catch {
      /* storage unavailable: selection still works in-memory */
    }
  }, [model]);

  return [model, setModel] as const;
}
