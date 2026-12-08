/**
 * Browser-side tool registry. TOOL_SPECS is derived from the same object that
 * holds the handlers, so a tool can never be advertised without an
 * implementation (a classic source of hallucinated calls).
 */

export interface ToolContext {
  runId: string;
  signal?: AbortSignal;
}

export interface ToolOutcome {
  name: string;
  ok: boolean;
  /** Always a string: this becomes the `content` of the tool message. */
  content: string;
  durationMs: number;
}

interface ToolDef {
  description: string;
  parameters: Record<string, unknown>; // JSON Schema
  timeoutMs?: number;
  handler: (args: Record<string, unknown>, ctx: ToolContext) => Promise<unknown>;
}

const DEFAULT_TIMEOUT_MS = 30_000;

/* ------------------------------------------------------- registry --- */

export const TOOLS: Record<string, ToolDef> = {
  get_weather: {
    description: 'Look up current weather for a city from the local cached dataset.',
    parameters: {
      type: 'object',
      properties: {
        city: { type: 'string', description: 'City name, e.g. "Paris"' },
        unit: { type: 'string', enum: ['celsius', 'fahrenheit'], default: 'celsius' },
      },
      required: ['city'],
      additionalProperties: false,
    },
    async handler(args) {
      // MOCK — replace with a read against the local cache on /data.
      const city = String(args.city);
      const unit = (args.unit as string) ?? 'celsius';
      await sleep(120);
      return { city, unit, temperature: unit === 'celsius' ? 14 : 57, conditions: 'overcast' };
    },
  },

  read_file: {
    description: 'Read a UTF-8 text file from the /data workspace.',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: 'Absolute path beneath /data/' },
        max_bytes: { type: 'integer', minimum: 1, maximum: 200_000, default: 20_000 },
      },
      required: ['path'],
      additionalProperties: false,
    },
    async handler(args, ctx) {
      const path = String(args.path);
      // Root is 95% full and shared; refuse anything outside the workspace.
      if (!path.startsWith('/data/')) {
        throw new Error('path must be under /data/');
      }
      const res = await fetch('/api/tools/read_file', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path, max_bytes: args.max_bytes ?? 20_000 }),
        signal: ctx.signal,
      });
      if (!res.ok) throw new Error(`read_file failed: HTTP ${res.status}`);
      return res.json();
    },
  },

  query_runs: {
    description: 'Query the run_events log for past agent activity.',
    parameters: {
      type: 'object',
      properties: {
        run_id: { type: 'string' },
        kind: { type: 'string', description: 'Filter by event kind, e.g. "tool.failed"' },
        limit: { type: 'integer', minimum: 1, maximum: 100, default: 20 },
      },
      required: [],
      additionalProperties: false,
    },
    async handler(args, ctx) {
      const res = await fetch('/api/tools/query_runs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(args),
        signal: ctx.signal,
      });
      if (!res.ok) throw new Error(`query_runs failed: HTTP ${res.status}`);
      return res.json();
    },
  },
};

/** The `tools` array sent on every turn. Generated, never hand-maintained. */
export const TOOL_SPECS = Object.entries(TOOLS).map(([name, def]) => ({
  type: 'function' as const,
  function: { name, description: def.description, parameters: def.parameters },
}));

/* ------------------------------------------------------- dispatch --- */

/**
 * Executes one parsed tool call. Never throws: a failure is returned as tool
 * content so the model can see the error and recover on the next step.
 */
export async function dispatchTool(
  name: string,
  args: Record<string, unknown>,
  ctx: ToolContext,
): Promise<ToolOutcome> {
  const started = performance.now();
  const finish = (ok: boolean, content: string): ToolOutcome => ({
    name,
    ok,
    content,
    durationMs: Math.round(performance.now() - started),
  });

  const def = TOOLS[name];
  if (!def) {
    return finish(
      false,
      JSON.stringify({
        error: `Unknown tool "${name}". Available: ${Object.keys(TOOLS).join(', ')}`,
      }),
    );
  }

  const missing = requiredKeys(def.parameters).filter((k) => !(k in args));
  if (missing.length) {
    return finish(false, JSON.stringify({ error: `Missing arguments: ${missing.join(', ')}` }));
  }

  const timer = new AbortController();
  const outer = ctx.signal;
  const onAbort = () => timer.abort();
  outer?.addEventListener('abort', onAbort, { once: true });
  const timeout = setTimeout(() => timer.abort(), def.timeoutMs ?? DEFAULT_TIMEOUT_MS);

  try {
    const value = await def.handler(args, { ...ctx, signal: timer.signal });
    return finish(true, typeof value === 'string' ? value : JSON.stringify(value));
  } catch (err) {
    const message =
      timer.signal.aborted && !outer?.aborted
        ? `Tool timed out after ${def.timeoutMs ?? DEFAULT_TIMEOUT_MS}ms`
        : err instanceof Error
          ? err.message
          : 'Unknown tool error';
    return finish(false, JSON.stringify({ error: message }));
  } finally {
    clearTimeout(timeout);
    outer?.removeEventListener('abort', onAbort);
  }
}

function requiredKeys(schema: Record<string, unknown>): string[] {
  const req = (schema as { required?: unknown }).required;
  return Array.isArray(req) ? req.filter((k): k is string => typeof k === 'string') : [];
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
