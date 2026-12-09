import { loadAsset, saveAsset } from './store'

export interface Attachment {
  id: string; kind: 'image' | 'video' | 'text'; name: string; mime: string
  w?: number; h?: number; frames?: { id: string; t: number }[]; text?: string
}
export interface RunFile { name: string; mime: string; assetId: string }
export interface RunResult {
  running?: boolean; ok?: boolean; exit?: number; timedOut?: boolean
  stdout?: string; stderr?: string; ms?: number; files?: RunFile[]; error?: string
}
export interface ToolRun {
  id: string; name: string; status: 'running' | 'done'; code?: string; ok?: boolean; exit?: number
  timedOut?: boolean; stdout?: string; stderr?: string; ms?: number; files?: RunFile[]
}
export interface Stats { ttft?: number; tps?: number; tokens?: number; totalMs?: number; thinkMs?: number }
export interface Message {
  id: string; role: 'user' | 'assistant'; content: string; createdAt: number
  reasoning?: string; thinkMs?: number; attachments?: Attachment[]
  model?: string; runId?: string; streaming?: boolean; stopped?: boolean; error?: string
  stats?: Stats; runs?: Record<number, RunResult>; synthetic?: boolean; tools?: ToolRun[]
}
export interface Conversation { id: string; title: string; createdAt: number; updatedAt: number; messages: Message[] }
export interface Settings {
  model: string; thinking: boolean; autoRun: boolean; temperature: number; maxTokens: number
  system: string; imgSide: number; frames: number; frameSide: number; token: string; theme: 'light' | 'dark'; sv?: number
}

export const DEFAULT_SYSTEM = `You are Qwen, running locally on an air-gapped research server. Be direct, precise and honest about uncertainty.
Math: write formulas in plain text / Unicode (x², √x, ∫, π), not LaTeX.
You CAN run Python: write it in one fenced \`\`\`python block. It executes in a sandbox with numpy, matplotlib, scipy, sympy and pandas, and no network. Use print() for results and plt.savefig('name.png') or plt.show() for figures. Write ONE complete script, then stop and wait for the output. Never write an execution result yourself, and only state numbers you have seen in an actual output.
After you receive a successful output, write the final answer once, in prose. Do not re-check, re-run or polish unless the output shows an error or the result is clearly wrong.
Web pages, games, dashboards and animations: write ONE complete, self-contained \`\`\`html block (inline CSS and JS, canvas allowed, no external CDN, no network). It opens in a side panel next to the chat where the user can play it. Never paste the same page twice.
Diagrams: a complete \`\`\`svg block, shown in the side panel.
Animation files: save a .gif with matplotlib FuncAnimation + PillowWriter, or write an html canvas animation.`
export const DEFAULTS: Settings = {
  model: 'qwen4', thinking: true, autoRun: true, temperature: 0.7, maxTokens: 12288,
  system: DEFAULT_SYSTEM, imgSide: 1024, frames: 8, frameSide: 512, token: '', theme: 'light',
}
export const SV = 4
const num = (v: any, d: number, lo: number, hi: number) => {
  const n = Number(v)
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : d
}
export function normSettings(s: Settings): Settings {
  return {
    ...s,
    temperature: num(s.temperature, 0.7, 0, 2),
    maxTokens: Math.round(num(s.maxTokens, 12288, 256, 32768)),
    imgSide: Math.round(num(s.imgSide, 1024, 256, 2048)),
    frames: Math.round(num(s.frames, 8, 2, 24)),
    frameSide: Math.round(num(s.frameSide, 512, 256, 1536)),
  }
}
const SKEY = 'flair2.settings.v2'

export function loadSettings(): Settings {
  let s: Settings = {
    ...DEFAULTS,
    theme: window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light',
  }
  try {
    const raw = JSON.parse(localStorage.getItem(SKEY) || '{}')
    if (raw && raw.sv !== SV) { delete raw.system; delete raw.autoRun; delete raw.maxTokens }
    s = { ...s, ...raw }
  } catch { /* ignore */ }
  s = { ...normSettings(s), sv: SV }
  document.documentElement.dataset.theme = s.theme
  return s
}

export function saveSettings(s: Settings) {
  try { localStorage.setItem(SKEY, JSON.stringify(s)) } catch { /* quota */ }
}

export const makeId = () => Date.now().toString(36) + Math.random().toString(36).substring(2)

export const fmtDur = (ms?: number) =>
  ms == null ? '–'
  : ms < 1000 ? `${Math.round(ms)}ms`
  : ms < 60000 ? `${(ms / 1000).toFixed(1)}s`
  : `${Math.floor(ms / 60000)}m${Math.round((ms % 60000) / 1000)}s`

export const fmtMs = fmtDur

export function relTime(ts: number) {
  const d = (Date.now() - ts) / 1000
  if (d < 60) return 'now'
  if (d < 3600) return `${Math.floor(d / 60)}m`
  if (d < 86400) return `${Math.floor(d / 3600)}h`
  return `${Math.floor(d / 86400)}d`
}

export function copyText(text: string): boolean {
  try {
    const ta = document.createElement('textarea')
    ta.value = text
    ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0'
    document.body.appendChild(ta)
    ta.select()
    const ok = document.execCommand('copy')
    ta.remove()
    return ok
  } catch { return false }
}

export async function streamChat(
  body: any, signal: AbortSignal,
  h: { onReasoning: (t: string) => void; onContent: (t: string) => void; onError: (m: string) => void },
) {
  const res = await fetch('/api/chat/stream', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
  })
  if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}: ${(await res.text().catch(() => '')).slice(0, 300)}`)
  const reader = res.body.getReader()
  const dec = new TextDecoder()
  let buf = ''
  const handle = (frame: string) => {
    for (const line of frame.split('\n')) {
      if (!line.startsWith('data:')) continue
      const d = line.slice(5).trim()
      if (!d || d === '[DONE]') continue
      try {
        const j = JSON.parse(d)
        if (j.error) { h.onError(typeof j.error === 'string' ? j.error : JSON.stringify(j.error)); continue }
        const delta = j.choices?.[0]?.delta
        if (delta?.reasoning_content) h.onReasoning(delta.reasoning_content)
        if (delta?.content) h.onContent(delta.content)
      } catch { /* partial frame */ }
    }
  }
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    buf += dec.decode(value, { stream: true }).replace(/\r\n/g, '\n')
    let i: number
    while ((i = buf.indexOf('\n\n')) >= 0) { handle(buf.slice(0, i)); buf = buf.slice(i + 2) }
  }
  if (buf.trim()) handle(buf)
}

export async function execCode(code: string, token: string, signal?: AbortSignal): Promise<RunResult> {
  const res = await fetch('/api/exec', {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', 'X-Flair-Token': token },
    body: JSON.stringify({ code, timeout: 30 }),
  })
  if (res.status === 401) {
    return { ok: false, error: 'Exec token missing or wrong. Open Settings and paste the contents of agent/backend/.exec_token' }
  }
  if (!res.ok) return { ok: false, error: `HTTP ${res.status}: ${(await res.text()).slice(0, 300)}` }
  const j = await res.json()
  const files: RunFile[] = []
  for (const f of j.files ?? []) {
    files.push({ name: f.name, mime: f.mime, assetId: await saveAsset(`data:${f.mime};base64,${f.b64}`) })
  }
  return { ok: j.ok, exit: j.exit_code, timedOut: j.timed_out, stdout: j.stdout, stderr: j.stderr, ms: j.ms, files }
}

export async function toApiMessages(msgs: Message[], system: string, vision: boolean) {
  const out: any[] = []
  if (system.trim()) out.push({ role: 'system', content: system })
  for (const m of msgs) {
    if (m.role === 'assistant') {
      if (m.content.trim()) out.push({ role: 'assistant', content: m.content })
      continue
    }
    const parts: any[] = []
    let text = m.content
    for (const a of m.attachments ?? []) {
      if (a.kind === 'text') {
        text += `\n\n[file: ${a.name}]\n\`\`\`\n${a.text}\n\`\`\``
      } else if (!vision) {
        text += `\n\n[${a.kind} "${a.name}" omitted: this model server has no vision]`
      } else if (a.kind === 'image') {
        const u = await loadAsset(a.id)
        if (u) parts.push({ type: 'image_url', image_url: { url: u } })
      } else if (a.kind === 'video') {
        text += `\n\n[video "${a.name}": ${a.frames!.length} frames sampled at t = ${a.frames!.map(f => f.t.toFixed(1) + 's').join(', ')}]`
        for (const f of a.frames!) {
          const u = await loadAsset(f.id)
          if (u) parts.push({ type: 'image_url', image_url: { url: u } })
        }
      }
    }
    if (parts.length) {
      out.push({ role: 'user', content: [...parts, { type: 'text', text: text.trim() || '(see attached)' }] })
    } else {
      out.push({ role: 'user', content: text })
    }
  }
  return out
}
