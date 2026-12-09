import { useEffect, useState } from "react";
import { CopyButton, Icon } from "./Icons";

interface RunEvent {
  event_id: string;
  seq: number;
  ts: number;
  event_type: string;
  data: Record<string, unknown>;
}

const TYPE_CLASS: Record<string, string> = {
  "turn.started": "ev-blue",
  "turn.completed": "ev-green",
  "turn.failed": "ev-red",
  "turn.cancelled": "ev-amber",
};

export function RunInspector({ runId, onClose }: { runId: string; onClose: () => void }) {
  const [events, setEvents] = useState<RunEvent[] | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    fetch(`/api/runs/${encodeURIComponent(runId)}`)
      .then((r) => {
        if (!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
      })
      .then((j) => alive && setEvents(j.events ?? []))
      .catch((e) => alive && setErr(String(e?.message ?? e)));
    return () => {
      alive = false;
    };
  }, [runId]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const t0 = events?.[0]?.ts ?? 0;

  return (
    <div className="overlay" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <div>
            <h3>Run timeline</h3>
            <code className="run-id">{runId}</code>
          </div>
          <div className="row">
            <CopyButton text={runId} label="Copy ID" />
            <button className="icon-btn" onClick={onClose} title="Close"><Icon name="x" /></button>
          </div>
        </div>
        <div className="modal-body">
          {err && <div className="banner bad">Could not load events: {err}</div>}
          {!events && !err && <div className="muted">Loading…</div>}
          {events && events.length === 0 && <div className="muted">No events recorded for this run.</div>}
          {events?.map((e) => (
            <details key={e.event_id} className="ev">
              <summary>
                <span className="ev-seq">#{e.seq}</span>
                <span className={`ev-type ${TYPE_CLASS[e.event_type] ?? ""}`}>{e.event_type}</span>
                <span className="ev-time">+{(e.ts - t0).toFixed(2)}s</span>
              </summary>
              <pre>{JSON.stringify(e.data, null, 2)}</pre>
            </details>
          ))}
        </div>
      </div>
    </div>
  );
}
