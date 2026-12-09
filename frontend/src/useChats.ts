import { useEffect, useRef, useState } from 'react'
import type { Attachment, Conversation, Message, RunResult, Settings } from './lib'
import { execCode, fmtDur, makeId, streamChat, toApiMessages } from './lib'
import { extractPython } from './Markdown'
import { shrinkAsset } from './prep'
import { dataContext } from './DataFiles'

const KEY = 'flair2.chats.v2'
const OLD_KEY = 'flair2.chats.v1'
const MAX_ROUNDS = 1
const ONE_SHOT = 'Output discipline: think briefly, then answer once. After you finish, do not re-read, re-check, re-verify or re-analyse your own output, and do not start another pass. For websites, games, 3D scenes, animations or SVG: reply with ONE complete self-contained html (or svg) code block and at most two sentences after it; do not run Python to test it. For data work: write one script, then stop and wait for the result.'
const hasArtifact = (t: string) => /(^|\n)\s*`{3,}\s*(html|svg)\b/i.test(t)
function cutAfterCode(text: string): string {
  const L = text.split('\n')
  let lastEnd = -1
  let i = 0
  while (i < L.length) {
    const f = L[i].match(/^\s*`{3,}\s*([\w+-]*)/)
    if (!f) { i++; continue }
    let j = i + 1
    while (j < L.length && !/^\s*`{3,}\s*$/.test(L[j])) j++
    if (j < L.length && ['python', 'py', 'python3'].includes((f[1] || '').toLowerCase())) lastEnd = j
    i = j + 1
  }
  return lastEnd < 0 ? text : L.slice(0, lastEnd + 1).join('\n')
}
const clip = (s = '', n = 4000) => (s.length > n ? s.slice(0, n) + '\n…[truncated]' : s)

function load(): Conversation[] {
  try {
    const raw = localStorage.getItem(KEY) ?? localStorage.getItem(OLD_KEY)
    const cs = JSON.parse(raw || '[]')
    if (!Array.isArray(cs)) return []
    return cs
      .filter((c: any) => c && typeof c.id === 'string' && Array.isArray(c.messages))
      .map((c: any): Conversation => ({
        id: c.id,
        title: c.title || 'Conversation',
        createdAt: c.createdAt || Date.now(),
        updatedAt: c.updatedAt || c.createdAt || Date.now(),
        messages: c.messages
          .filter((m: any) => m && (m.role === 'user' || m.role === 'assistant'))
          .map((m: any) => ({
            ...m,
            content: typeof m.content === 'string' ? m.content : '',
            streaming: false,
            runs: m.runs ? Object.fromEntries(Object.entries(m.runs).filter(([, r]: any) => !r?.running)) : undefined,
          })),
      }))
      .sort((a: Conversation, b: Conversation) => b.updatedAt - a.updatedAt)
  } catch { return [] }
}

export interface Live { phase: 'wait' | 'think' | 'answer'; tokens: number; tps: number; startedAt: number }

export function useChats(settings: Settings, caps: any) {
  const [convs, setConvs] = useState<Conversation[]>(load)
  const [activeId, setActiveId] = useState<string>(() => convs[0]?.id ?? '')
  const [busy, setBusy] = useState(false)
  const [live, setLive] = useState<Live | null>(null)

  const convRef = useRef(convs)
  const sRef = useRef(settings); sRef.current = settings
  const cRef = useRef(caps); cRef.current = caps
  const aRef = useRef(activeId); aRef.current = activeId
  const abort = useRef<AbortController | null>(null)
  const busyRef = useRef(false)

  useEffect(() => {
    const t = setTimeout(() => {
      try { localStorage.setItem(KEY, JSON.stringify(convs.slice(0, 100))) } catch { /* quota */ }
    }, 600)
    return () => clearTimeout(t)
  }, [convs])

  function commit(fn: (c: Conversation[]) => Conversation[]) { convRef.current = fn(convRef.current); setConvs(convRef.current) }
  const getConv = (id: string) => convRef.current.find(c => c.id === id)
  function patch(cid: string, mid: string, p: Partial<Message> | ((m: Message) => Partial<Message>)) {
    commit(cs => cs.map(c => c.id !== cid ? c : {
      ...c, messages: c.messages.map(m => m.id !== mid ? m : { ...m, ...(typeof p === 'function' ? p(m) : p) }),
    }))
  }

  function newChat(): string {
    const cur = getConv(aRef.current)
    if (cur && !cur.messages.length) return cur.id
    const c: Conversation = { id: makeId(), title: 'New conversation', createdAt: Date.now(), updatedAt: Date.now(), messages: [] }
    commit(cs => [c, ...cs])
    aRef.current = c.id
    setActiveId(c.id)
    return c.id
  }
  function deleteConv(id: string) {
    commit(cs => cs.filter(c => c.id !== id))
    if (aRef.current === id) { const n = convRef.current[0]?.id ?? ''; aRef.current = n; setActiveId(n) }
  }
  function select(id: string) { aRef.current = id; setActiveId(id) }

  function hardReset() {
    busyRef.current = false
    abort.current = null
    setBusy(false)
    setLive(null)
    commit(cs => cs.map(c => ({
      ...c, messages: c.messages.map(m => m.streaming ? { ...m, streaming: false, stopped: true } : m),
    })))
  }

  async function guarded(fn: () => Promise<void>) {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    try { await fn() }
    catch (e) { console.error('chat turn failed', e) }
    finally { busyRef.current = false; setBusy(false); setLive(null); abort.current = null }
  }

  async function execAndStore(cid: string, mid: string, idx: number, code: string) {
    const set = (r: RunResult) => patch(cid, mid, m => ({ runs: { ...(m.runs || {}), [idx]: r } }))
    set({ running: true })
    try { set(await execCode(code, sRef.current.token, abort.current?.signal)) }
    catch (e: any) { set({ ok: false, error: e.name === 'AbortError' ? 'cancelled' : e.message || String(e) }) }
  }

  async function feed(cid: string, mid: string, idx: number, depth: number, manual = false) {
    const r = getConv(cid)?.messages.find(m => m.id === mid)?.runs?.[idx]
    if (!r || r.running) return
    const s = sRef.current
    const vision = cRef.current?.vision?.[s.model] !== false
    const atts: Attachment[] = []
    if (vision) {
      for (const f of r.files || []) {
        if (!f.mime.startsWith('image/')) continue
        try { atts.push({ id: await shrinkAsset(f.assetId, s.imgSide), kind: 'image', name: f.name, mime: 'image/jpeg' }) } catch { /* skip */ }
      }
    }
    const names = (r.files || []).map(f => f.name)
    const text = [
      `Execution result (${r.error ? 'could not run' : r.timedOut ? 'timed out' : r.ok ? 'ok' : 'exit ' + r.exit}, ${fmtDur(r.ms)}):`,
      r.error,
      r.stdout && 'stdout:\n' + clip(r.stdout),
      r.stderr && 'stderr:\n' + clip(r.stderr, 3000),
      names.length ? 'Files produced: ' + names.join(', ') + (atts.length ? ' (images attached)' : '') : '',
    ].filter(Boolean).join('\n\n')
    const okRun = !!r.ok && !r.error && !r.timedOut
    const tail = manual ? '' : okRun
      ? '\n\nThe code ran successfully. Write your final answer now, once, in prose, from this output only. No code, no re-checking, no further analysis of your own answer.'
      : '\n\nThe code failed. Fix it and reply with one corrected script.'
    const um: Message = { id: makeId(), role: 'user', content: text + tail, createdAt: Date.now(), synthetic: true, attachments: atts.length ? atts : undefined }
    commit(cs => cs.map(c => c.id !== cid ? c : { ...c, messages: [...c.messages, um] }))
    await runTurn(cid, depth + 1, manual || !okRun)
  }

  async function runTurn(cid: string, depth: number, allowRun = true): Promise<void> {
    const s = sRef.current
    const aid = makeId()
    const runId = 'run_' + makeId()
    const asst: Message = { id: aid, role: 'assistant', content: '', createdAt: Date.now(), model: s.model, runId, streaming: true }
    commit(cs => cs.map(c => c.id !== cid ? c : { ...c, messages: [...c.messages, asst] }))
    const history = getConv(cid)!.messages.slice(0, -1)
    const vision = cRef.current?.vision?.[s.model] !== false
    const ac = new AbortController()
    abort.current = ac

    let content = '', reasoning = '', chunks = 0, error = ''
    let t0 = performance.now(), tFirst = 0, tThink = 0, tAnswer = 0, raf = 0
    setLive({ phase: 'wait', tokens: 0, tps: 0, startedAt: t0 })
    const flush = () => {
      raf = 0
      const now = performance.now()
      patch(cid, aid, { content, reasoning, thinkMs: tThink ? (tAnswer || now) - tThink : 0 })
      setLive({
        phase: tAnswer ? 'answer' : tThink ? 'think' : 'wait', tokens: chunks,
        tps: tFirst && chunks > 2 ? chunks / ((now - tFirst) / 1000) : 0, startedAt: t0,
      })
    }
    const sched = () => { if (!raf) raf = requestAnimationFrame(flush) }

    try {
      const instr = (() => { try { return (localStorage.getItem('flair2.instructions') || '').trim() } catch { return '' } })()
      const system = [s.system, ONE_SHOT, instr && 'User custom instructions:\n' + instr, dataContext()].filter(Boolean).join('\n\n')
      const messages = await toApiMessages(history, system, vision)
      const body: any = { run_id: runId, model_id: s.model, messages, temperature: s.temperature, max_tokens: allowRun ? s.maxTokens : Math.min(s.maxTokens, 4096) }
      if (!s.thinking || !allowRun) body.chat_template_kwargs = { enable_thinking: false }
      t0 = performance.now()
      await streamChat(body, ac.signal, {
        onReasoning: t => { const n = performance.now(); if (!tFirst) tFirst = n; if (!tThink) tThink = n; reasoning += t; chunks++; sched() },
        onContent: t => { const n = performance.now(); if (!tFirst) tFirst = n; if (!tAnswer) tAnswer = n; content += t; chunks++; sched() },
        onError: m => { error = m },
      })
    } catch (e: any) { if (e.name !== 'AbortError') error = e.message || String(e) }

    if (raf) cancelAnimationFrame(raf)
    const end = performance.now()
    const stopped = ac.signal.aborted
    const thinkMs = tThink ? (tAnswer || end) - tThink : 0
    patch(cid, aid, {
      content, reasoning, thinkMs, streaming: false, stopped, error: error || undefined,
      stats: {
        ttft: tFirst ? tFirst - t0 : undefined,
        tps: tFirst && chunks > 2 ? chunks / ((end - tFirst) / 1000) : undefined,
        tokens: chunks, totalMs: end - t0, thinkMs,
      },
    })
    if (error || stopped) return

    if (allowRun && s.autoRun && depth < MAX_ROUNDS && !hasArtifact(content)) {
      const blocks = extractPython(content)
      const idx = blocks.length - 1
      if (idx >= 0 && !blocks[idx].open) {
        const cut = cutAfterCode(content)
        if (cut !== content) { content = cut; patch(cid, aid, { content }) }
        await execAndStore(cid, aid, idx, blocks[idx].code)
        if (ac.signal.aborted) return
        const rr = getConv(cid)?.messages.find(m => m.id === aid)?.runs?.[idx]
        if (!rr || rr.error) return
        await feed(cid, aid, idx, depth)
      }
    }
  }

  async function send(text: string, atts: Attachment[]) {
    await guarded(async () => {
      let cid = aRef.current
      if (!getConv(cid)) cid = newChat()
      const um: Message = { id: makeId(), role: 'user', content: text, attachments: atts.length ? atts : undefined, createdAt: Date.now() }
      commit(cs => cs.map(c => c.id !== cid ? c : {
        ...c, updatedAt: Date.now(),
        title: c.messages.length ? c.title : (text || atts[0]?.name || 'Attachment').slice(0, 48),
        messages: [...c.messages, um],
      }))
      await runTurn(cid, 0)
    })
  }

  async function regenerate() {
    await guarded(async () => {
      const cid = aRef.current
      const c = getConv(cid)
      if (!c) return
      let i = c.messages.length - 1
      while (i >= 0 && c.messages[i].role !== 'user') i--
      if (i < 0) return
      const keep = i + 1
      commit(cs => cs.map(x => x.id !== cid ? x : { ...x, messages: x.messages.slice(0, keep) }))
      await runTurn(cid, 0)
    })
  }

  async function editAndResend(mid: string, text: string) {
    await guarded(async () => {
      const cid = aRef.current
      const c = getConv(cid)
      if (!c) return
      const i = c.messages.findIndex(m => m.id === mid)
      if (i < 0 || c.messages[i].role !== 'user') return
      commit(cs => cs.map(x => x.id !== cid ? x : {
        ...x, updatedAt: Date.now(),
        title: i === 0 && text ? text.slice(0, 48) : x.title,
        messages: [...x.messages.slice(0, i), { ...x.messages[i], content: text }],
      }))
      await runTurn(cid, 0)
    })
  }
  const stop = () => {
    const ac = abort.current
    if (ac) ac.abort()
    setTimeout(() => { if (busyRef.current && abort.current === ac) hardReset() }, 2500)
  }
  const runCode = (mid: string, idx: number, code: string) => { void execAndStore(aRef.current, mid, idx, code) }
  const sendOutput = (mid: string, idx: number) => { void guarded(() => feed(aRef.current, mid, idx, 0, true)) }

  const active = convs.find(c => c.id === activeId)
  const W = window as any
  W.__flairConvs = convs
  W.__flairActive = activeId
  const fn = useRef<any>({})
  fn.current = { editAndResend, select, newChat, deleteConv, stop }
  useEffect(() => {
    const on = (n: string, f: (e: any) => void) => { window.addEventListener(n, f); return () => window.removeEventListener(n, f) }
    const offs = [
      on('flair:edit', e => { const d = e.detail || {}; if (d.id) void fn.current.editAndResend(d.id, String(d.text ?? '')) }),
      on('flair:select', e => { if (e.detail?.id) fn.current.select(e.detail.id) }),
      on('flair:new', () => { fn.current.newChat() }),
      on('flair:delete', e => { if (e.detail?.id) fn.current.deleteConv(e.detail.id) }),
      on('flair:stop', () => { fn.current.stop() }),
    ]
    return () => offs.forEach(f => f())
  }, [])
  return { convs, active, activeId, select, busy, live, send, stop, regenerate, newChat, deleteConv, runCode, sendOutput, editAndResend, reset: hardReset }
}
