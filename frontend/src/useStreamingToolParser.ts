import { useCallback, useEffect, useRef, useState } from 'react';

/* ---------- Wire types (canonical shape emitted by ModelRouter) ---------- */

export type FinishReason = 'stop' | 'length' | 'tool_calls' | 'error';

export interface ToolCallDelta {
  index: number;
  id?: string;
  type?: 'function';
  function?: { name?: string; arguments?: string };
}

export interface ChatChunk {
  choices?: Array<{
    index?: number;
    delta?: {
      content?: string;
      reasoning_content?: string;
      tool_calls?: ToolCallDelta[];
    };
    finish_reason?: FinishReason | null;
  }>;
  error?: { message: string };
}

/* ---------- Output types ---------- */

export interface ParsedToolCall {
  id: string;
  name: string;
  args: Record<string, unknown>;
  rawArguments: string;
}

export type ToolCallResult =
  | { ok: true; call: ParsedToolCall }
  | { ok: false; id: string; name: string; rawArguments: string; error: string };

export type StreamStatus = 'idle' | 'streaming' | 'done' | 'aborted' | 'error';

export interface StreamState {
  status: StreamStatus;
  content: string;
  reasoning: string;
  toolCalls: ToolCallResult[];
  finishReason: FinishReason | null;
  error: string | null;
}

export interface UseStreamingToolParserOptions {
  /** Fires once per tool call, only after finish_reason === "tool_calls". */
  onToolCall?: (result: ToolCallResult) => void;
  /** Fires once per run with the final turn snapshot. Not affected by stale state. */
  onFinish?: (turn: {
    content: string;
    reasoning: string;
    toolCalls: ToolCallResult[];
    finishReason: FinishReason | null;
    status: Exclude<StreamStatus, 'idle' | 'streaming'>;
    error: string | null;
  }) => void;
}

const INITIAL: StreamState = {
  status: 'idle',
  content: '',
  reasoning: '',
  toolCalls: [],
  finishReason: null,
  error: null,
};

/* ---------- Pure accumulator (no React; unit-testable) ---------- */

interface Slot {
  id: string;
  name: string;
  args: string;
}

export class ToolCallAccumulator {
  private slots = new Map<number, Slot>();

  get pending(): number {
    return this.slots.size;
  }

  push(deltas: ToolCallDelta[]): void {
    for (const d of deltas) {
      const idx = d.index ?? 0;
      let slot = this.slots.get(idx);
      if (!slot) {
        slot = { id: '', name: '', args: '' };
        this.slots.set(idx, slot);
      }
      if (d.id) slot.id = d.id;
      if (d.function?.name) slot.name = d.function.name;            // name: replace
      if (d.function?.arguments) slot.args += d.function.arguments; // args: append
    }
  }

  /** Parse every accumulated call, then reset. Never throws. */
  flush(opts: { truncated?: boolean } = {}): ToolCallResult[] {
    const out = [...this.slots.entries()]
      .sort(([a], [b]) => a - b)
      .map(([idx, slot]) => parseSlot(idx, slot, !!opts.truncated));
    this.slots.clear();
    return out;
  }
}

function parseSlot(idx: number, slot: Slot, truncated: boolean): ToolCallResult {
  const id = slot.id || `call_${idx}`;
  const fail = (error: string): ToolCallResult => ({
    ok: false,
    id,
    name: slot.name,
    rawArguments: slot.args,
    error,
  });

  if (truncated) return fail('Stream ended before a complete finish_reason; arguments incomplete');
  if (!slot.name) return fail('Tool call has no function name');

  const raw = slot.args.trim() === '' ? '{}' : slot.args;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch (e) {
    return fail(`Invalid JSON arguments: ${(e as Error).message}`);
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    return fail('Arguments must be a JSON object');
  }
  return {
    ok: true,
    call: { id, name: slot.name, args: parsed as Record<string, unknown>, rawArguments: raw },
  };
}

/* ---------- SSE reader ---------- */

/** Yields the `data:` payload of each SSE event. Handles CRLF and split chunks. */
export async function* readSSEData(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let data: string[] = [];

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done || !value) break;
      buffer += decoder.decode(value, { stream: true });

      let nl: number;
      while ((nl = buffer.indexOf('\n')) !== -1) {
        const line = buffer.slice(0, nl).replace(/\r$/, '');
        buffer = buffer.slice(nl + 1);
        if (line === '') {
          if (data.length) {
            yield data.join('\n');
            data = [];
          }
        } else if (line.startsWith('data:')) {
          data.push(line.slice(5).replace(/^ /, ''));
        }
        // ':' comments and other SSE fields are ignored
      }
    }

    buffer += decoder.decode();
    const tail = buffer.replace(/\r$/, '');
    if (tail.startsWith('data:')) data.push(tail.slice(5).replace(/^ /, ''));
    if (data.length) yield data.join('\n');
  } finally {
    void reader.cancel().catch(() => {});
  }
}

/* ---------- Hook ---------- */

export function useStreamingToolParser(options: UseStreamingToolParserOptions = {}) {
  const [state, setState] = useState<StreamState>(INITIAL);
  const abortRef = useRef<AbortController | null>(null);
  const optsRef = useRef(options);

  useEffect(() => {
    optsRef.current = options;
  });
  useEffect(() => () => abortRef.current?.abort(), []);

  const cancel = useCallback(() => abortRef.current?.abort(), []);

  const reset = useCallback(() => {
    abortRef.current?.abort();
    setState(INITIAL);
  }, []);

  /** POSTs the chat turn and streams the normalized response into state. */
  const run = useCallback(async (url: string, body: unknown): Promise<void> => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    const acc = new ToolCallAccumulator();
    let finish: FinishReason | null = null;
    let content = '';
    let reasoning = '';
    const collected: ToolCallResult[] = [];

    const emit = (results: ToolCallResult[]) => {
      if (results.length === 0) return;
      collected.push(...results);
      setState((s) => ({ ...s, toolCalls: [...s.toolCalls, ...results] }));
      for (const r of results) optsRef.current.onToolCall?.(r);
    };

    setState({ ...INITIAL, status: 'streaming' });

    try {
      const res = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      for await (const data of readSSEData(res.body)) {
        if (data === '[DONE]') break;

        let chunk: ChatChunk;
        try {
          chunk = JSON.parse(data) as ChatChunk;
        } catch {
          throw new Error('Malformed SSE JSON from server');
        }
        if (chunk.error) throw new Error(chunk.error.message);

        for (const choice of chunk.choices ?? []) {
          const d = choice.delta ?? {};

          if (d.content || d.reasoning_content) {
            content += d.content ?? '';
            reasoning += d.reasoning_content ?? '';
            setState((s) => ({
              ...s,
              content: s.content + (d.content ?? ''),
              reasoning: s.reasoning + (d.reasoning_content ?? ''),
            }));
          }

          if (d.tool_calls?.length) acc.push(d.tool_calls);

          if (choice.finish_reason) {
            finish = choice.finish_reason;
            setState((s) => ({ ...s, finishReason: finish }));
            // Parse only at the terminal signal, never per fragment.
            if (finish === 'tool_calls') emit(acc.flush());
          }
        }
      }

      // Fallback: calls still pending at stream end. Parse them, but flag as
      // truncated unless the stream finished cleanly.
      if (acc.pending > 0) {
        const truncated = finish === null || finish === 'error' || finish === 'length';
        emit(acc.flush({ truncated }));
      }

      setState((s) => ({ ...s, status: 'done' }));
      optsRef.current.onFinish?.({
        content, reasoning, toolCalls: collected,
        finishReason: finish, status: 'done', error: null,
      });
    } catch (err) {
      // A newer run replaced this one; don't clobber its state.
      if (controller.signal.aborted && abortRef.current !== controller) return;

      if (acc.pending > 0) emit(acc.flush({ truncated: true }));

      if (controller.signal.aborted) {
        setState((s) => ({ ...s, status: 'aborted' }));
        optsRef.current.onFinish?.({
          content, reasoning, toolCalls: collected,
          finishReason: finish, status: 'aborted', error: null,
        });
      } else {
        const msg = err instanceof Error ? err.message : 'Unknown stream error';
        setState((s) => ({
          ...s,
          status: 'error',
          error: msg,
        }));
        optsRef.current.onFinish?.({
          content, reasoning, toolCalls: collected,
          finishReason: finish, status: 'error', error: msg,
        });
      }
    } finally {
      if (abortRef.current === controller) abortRef.current = null;
    }
  }, []);

  return { ...state, run, cancel, reset };
}
