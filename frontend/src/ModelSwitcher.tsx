import { useId } from 'react';
import { MODEL_OPTIONS, type ModelId } from './models';

interface ModelSwitcherProps {
  value: ModelId;
  onChange: (next: ModelId) => void;
  /** Disable while a turn is streaming so a run can't switch models mid-flight. */
  disabled?: boolean;
  className?: string;
}

/**
 * Accessible segmented control built on native radio inputs.
 * Keyboard (Tab / Arrow keys), screen-reader grouping, and disabled
 * semantics come from the browser. Visual state uses Tailwind peer-* utilities.
 */
export function ModelSwitcher({
  value,
  onChange,
  disabled = false,
  className = '',
}: ModelSwitcherProps) {
  const groupName = useId();
  const active = MODEL_OPTIONS.find((m) => m.id === value);

  return (
    <fieldset disabled={disabled} className={`min-w-0 border-0 p-0 ${className}`}>
      <legend className="sr-only">Language model</legend>

      <div className="inline-flex gap-1 rounded-xl border border-slate-700 bg-slate-900 p-1">
        {MODEL_OPTIONS.map((opt) => (
          <label key={opt.id} className="relative">
            <input
              type="radio"
              name={groupName}
              value={opt.id}
              checked={opt.id === value}
              onChange={() => onChange(opt.id)}
              className="peer sr-only"
            />
            <span
              className="flex cursor-pointer flex-col rounded-lg px-4 py-2 text-left
                         text-slate-300 transition-colors hover:bg-slate-800
                         peer-checked:bg-indigo-600 peer-checked:text-white
                         peer-focus-visible:ring-2 peer-focus-visible:ring-indigo-400
                         peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-slate-900
                         peer-disabled:cursor-not-allowed peer-disabled:opacity-50"
            >
              <span className="text-sm font-semibold">{opt.label}</span>
              <span className="text-xs opacity-80">{opt.hint}</span>
            </span>
          </label>
        ))}
      </div>

      <span className="sr-only" aria-live="polite">
        Active model: {active?.label}
      </span>
    </fieldset>
  );
}
