import { useCallback, useEffect, useRef, useState } from 'react';
import { ModelSwitcher } from './ModelSwitcher';
import { useModelSelection, type ModelId } from './models';
import {
  useStreamingToolParser,
  type FinishReason,
  type ToolCallResult,
} from './useStreamingToolParser';
import { TOOL_SPECS, dispatchTool, type ToolOutcome } from './tools';

/* ------------------------------------------------------------- types --- */

export interface ToolCallWire {
  id: string;
  type: 'function';
  function: { name: string; arguments: string };
}

export interface ChatMessage {
  role: 'system' | 'user' | 'assistant' | 'tool';
  content: string | null;
  tool_calls?: ToolCallWire[];
  tool_call_id?: string;
  name?: string;
}

const MAX_STEPS = 8;
const SYSTEM: ChatMessage = {
  role: 'system',
  content:
    'You are a local agent running air-gapped. Use the provided tools when they help. ' +
    'There is no internet access.',
};

/* --------------------------------------------------------- component --- */

export function ChatComposer() {
  const [model, setModel] = useModelSelection();
  const [history, setHistory] = useState<ChatMessage[]>([SYSTEM]);
  const [draft, setDraft] = useState('');
  const [toolLog, setToolLog] = useState<ToolOutcome[]>([]);
  const [loopError, setLoopError] = useState<string | null>(null);

  const runIdRef = useRef<string>(`run_${crypto.randomUUID().replace(/-/g, '')}`);
  const turnRef = useRef<((t: TurnSnapshot) => void) | null>(null);
  const bottomRef = useRef<HTMLDivElement>(null);

  // onFinish resolves the promise the loop is awaiting. This is why the hook
  // needed the patch: reading chat.content here would see a stale render.
  const chat = useStreamingToolParser({
    onFinish: (snapshot) => {
      const resolve = turnRef.current;
      turnRef.current = null;
      resolve?.(snapshot);
    },
  });

  const streaming = chat.status === 'streaming';

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [history, chat.content]);

  const logEvent = useCallback(
    (kind: string, payload: unknown) => {
      void fetch(`/api/runs/${runIdRef.current}/events`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ kind, model_id: model, payload }),
        keepalive: true,
      }).catch(() => {
        /* the log is best-effort; never block the UI on it */
      });
    },
    [model],
  );

  const runTurn = useCallback(
    (messages: ChatMessage[], step: number): Promise<TurnSnapshot> =>
      new Promise((resolve) => {
        turnRef.current = resolve;
        void chat.run('/api/chat/stream', {
          model_id: model,
          messages,
          tools: TOOL_SPECS,
          run_id: runIdRef.current,
          step,
        });
      }),
    [chat, model],
  );

  const send = useCallback(async () => {
    const text = draft.trim();
    if (!text || streaming) return;

    setDraft('');
    setLoopError(null);

    // The model only ever sees `working`; `history` is the committed view.
    let working: ChatMessage[] = [...history, { role: 'user', content: text }];
    setHistory(working);

    for (let step = 0; step < MAX_STEPS; step++) {
      const turn = await runTurn(working, step);

      if (turn.status === 'aborted') return;
      if (turn.status === 'error') {
        setLoopError(turn.error ?? 'Stream failed');
        return;
      }

      const assistant: ChatMessage = {
        role: 'assistant',
        content: turn.content || null,
        ...(turn.toolCalls.length
          ? { tool_calls: turn.toolCalls.map(toWire) }
          : {}),
      };
      working = [...working, assistant];
      setHistory(working);

      if (turn.finishReason !== 'tool_calls' || turn.toolCalls.length === 0) return;

      // Fail fast on a malformed call rather than feeding the model garbage.
      const broken = turn.toolCalls.find((t) => !t.ok);
      if (broken && !broken.ok) {
        setLoopError(`Model emitted an unusable tool call: ${broken.error}`);
        logEvent('tool.failed', { id: broken.id, error: broken.error, raw: broken.rawArguments });
        return;
      }

      const results: ChatMessage[] = [];
      for (const result of turn.toolCalls) {
        if (!result.ok) continue;
        const { id, name, args } = result.call;
        logEvent('tool.started', { id, name, args });

        const outcome = await dispatchTool(name, args, { runId: runIdRef.current });
        setToolLog((prev) => [...prev, outcome]);
        logEvent(outcome.ok ? 'tool.succeeded' : 'tool.failed', {
          id,
          name,
          durationMs: outcome.durationMs,
          ...(outcome.ok ? {} : { error: outcome.content }),
        });

        results.push({
          role: 'tool',
          tool_call_id: id,
          name,
          content: outcome.content,
        });
      }

      // Every tool_call id must be answered or the next turn 400s upstream.
      working = [...working, ...results];
      setHistory(working);
    }

    setLoopError(`Stopped after ${MAX_STEPS} tool steps without a final answer.`);
  }, [draft, history, logEvent, runTurn, streaming]);

  const newRun = useCallback(() => {
    chat.reset();
    runIdRef.current = `run_${crypto.randomUUID().replace(/-/g, '')}`;
    setHistory([SYSTEM]);
    setToolLog([]);
    setLoopError(null);
  }, [chat]);

  return (
    <div className="flex h-full flex-col bg-slate-950 text-slate-100">
      <header className="flex items-center justify-between gap-4 border-b border-slate-800 px-6 py-3">
        <div className="min-w-0">
          <h1 className="text-sm font-semibold">Local Agent</h1>
          <p className="truncate font-mono text-xs text-slate-500">{runIdRef.current}</p>
        </div>
        <div className="flex items-center gap-3">
          <ModelSwitcher value={model} onChange={setModel} disabled={streaming} />
          <button
            type="button"
            onClick={newRun}
            disabled={streaming}
            className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-300
                       hover:bg-slate-800 disabled:opacity-40"
          >
            New run
          </button>
        </div>
      </header>

      <main className="flex-1 space-y-4 overflow-y-auto px-6 py-4">
        {history.filter((m) => m.role !== 'system').map((m, i) => (
          <MessageBubble key={i} message={m} />
        ))}

        {streaming && (chat.content || chat.reasoning) && (
          <StreamingBubble content={chat.content} reasoning={chat.reasoning} />
        )}
        {streaming && !chat.content && (
          <p className="text-xs text-slate-500">Waiting on {model}…</p>
        )}

        {toolLog.length > 0 && <ToolTimeline entries={toolLog} />}

        {(loopError || chat.error) && (
          <div
            role="alert"
            className="rounded-lg border border-red-800 bg-red-950/60 px-4 py-3 text-sm text-red-200"
          >
            {loopError ?? chat.error}
          </div>
        )}
        <div ref={bottomRef} />
      </main>

      <footer className="border-t border-slate-800 p-4">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
          className="flex gap-2"
        >
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault();
                void send();
              }
            }}
            rows={2}
            placeholder="Ask the agent… (Enter to send, Shift+Enter for a newline)"
            aria-label="Message"
            className="flex-1 resize-none rounded-xl border border-slate-700 bg-slate-900 px-4 py-3
                       text-sm placeholder:text-slate-600 focus:border-indigo-500 focus:outline-none"
          />
          {streaming ? (
            <button
              type="button"
              onClick={chat.cancel}
              className="rounded-xl bg-red-600 px-5 text-sm font-semibold hover:bg-red-500"
            >
              Stop
            </button>
          ) : (
            <button
              type="submit"
              disabled={!draft.trim()}
              className="rounded-xl bg-indigo-600 px-5 text-sm font-semibold
                         hover:bg-indigo-500 disabled:opacity-40"
            >
              Send
            </button>
          )}
        </form>
      </footer>
    </div>
  );
}

/* ----------------------------------------------------------- helpers --- */

interface TurnSnapshot {
  content: string;
  reasoning: string;
  toolCalls: ToolCallResult[];
  finishReason: FinishReason | null;
  status: 'done' | 'aborted' | 'error';
  error: string | null;
}

/** Re-serialize to the exact wire shape both runtimes expect on the next turn. */
function toWire(r: ToolCallResult): ToolCallWire {
  return r.ok
    ? {
        id: r.call.id,
        type: 'function',
        function: { name: r.call.name, arguments: JSON.stringify(r.call.args) },
      }
    : { id: r.id, type: 'function', function: { name: r.name, arguments: r.rawArguments } };
}

function MessageBubble({ message }: { message: ChatMessage }) {
  if (message.role === 'tool') {
    return (
      <details className="rounded-lg border border-slate-800 bg-slate-900/60 px-4 py-2 text-xs">
        <summary className="cursor-pointer text-emerald-400">
          tool result · {message.name}
        </summary>
        <pre className="mt-2 overflow-x-auto whitespace-pre-wrap text-slate-400">
          {message.content}
        </pre>
      </details>
    );
  }

  const mine = message.role === 'user';
  return (
    <div className={mine ? 'flex justify-end' : 'flex justify-start'}>
      <div
        className={`max-w-[75ch] whitespace-pre-wrap rounded-2xl px-4 py-3 text-sm ${
          mine ? 'bg-indigo-600 text-white' : 'bg-slate-900 text-slate-100'
        }`}
      >
        {message.content}
        {message.tool_calls?.map((tc) => (
          <p key={tc.id} className="mt-2 font-mono text-xs text-amber-300">
            → {tc.function.name}({tc.function.arguments})
          </p>
        ))}
      </div>
    </div>
  );
}

function StreamingBubble({ content, reasoning }: { content: string; reasoning: string }) {
  return (
    <div className="flex justify-start">
      <div className="max-w-[75ch] rounded-2xl bg-slate-900 px-4 py-3 text-sm">
        {reasoning && (
          <details className="mb-2 text-xs text-slate-500">
            <summary className="cursor-pointer">reasoning</summary>
            <p className="mt-1 whitespace-pre-wrap">{reasoning}</p>
          </details>
        )}
        <p className="whitespace-pre-wrap">
          {content}
          <span className="ml-0.5 inline-block h-4 w-2 animate-pulse bg-slate-400 align-middle" />
        </p>
      </div>
    </div>
  );
}

function ToolTimeline({ entries }: { entries: ToolOutcome[] }) {
  return (
    <ul className="space-y-1 text-xs text-slate-500">
      {entries.map((e, i) => (
        <li key={i}>
          <span className={e.ok ? 'text-emerald-400' : 'text-red-400'}>
            {e.ok ? '✓' : '✗'}
          </span>{' '}
          {e.name} · {e.durationMs}ms
        </li>
      ))}
    </ul>
  );
}
