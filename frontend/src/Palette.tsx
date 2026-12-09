import { useEffect, useRef, useState } from 'react'
import type { Conversation } from './lib'

const W = window as any
const INSTR_KEY = 'flair2.instructions'
const getInstr = () => { try { return localStorage.getItem(INSTR_KEY) || '' } catch { return '' } }
const fire = (name: string, detail?: any) => window.dispatchEvent(new CustomEvent(name, { detail }))
const slug = (t: string) => (t || 'chat').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 40) || 'chat'

function download(name: string, text: string, mime: string) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([text], { type: mime }))
  a.download = name
  document.body.appendChild(a); a.click(); a.remove()
  setTimeout(() => URL.revokeObjectURL(a.href), 3000)
}

function toMarkdown(c: Conversation) {
  const out: string[] = [`# ${c.title}`, `_exported ${new Date().toLocaleString()}_`, '']
  for (const m of c.messages) {
    if (m.synthetic) { out.push('**Execution output returned to model**', '', '```', m.content || '', '```', ''); continue }
    out.push(m.role === 'user' ? '## You' : `## ${m.model || 'Model'}`, '')
    for (const a of m.attachments || []) out.push(`*[attachment: ${a.name}]*`)
    out.push(m.content || '', '')
  }
  return out.join('\n')
}

export function CtxMeter({ conv, caps }: { conv: any; caps: any }) {
  const msgs: any[] = conv?.messages || []
  let chars = getInstr().length + 1800
  let extra = 0
  for (const m of msgs) {
    chars += (m.content || '').length
    for (const a of m.attachments || []) {
      if (a.kind === 'image') extra += 1000
      else if (a.kind === 'video') extra += 300 * (a.frames?.length || 8)
      else chars += (a.text || '').length
    }
  }
  const used = Math.round(chars / 3.6 + extra)
  const max = Number(caps?.n_ctx) || 0
  const fmt = (n: number) => (n >= 1000 ? (n / 1000).toFixed(1) + 'k' : String(n))
  return (
    <div className="ctxm mono">
      {msgs.length > 0 && (
        <span className={max && used / max > 0.6 ? 'warn' : ''} title="rough estimate of prompt size">
          prompt ≈ {fmt(used)}{max ? ' / ' + fmt(max) : ''}
        </span>
      )}
      <button onClick={() => fire('flair:palette')} title="search chats and actions">⌘K</button>
    </div>
  )
}

type Item = { key: string; kind: string; label: string; hint?: string; run: () => void }

export function Palette() {
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [sel, setSel] = useState(0)
  const [instr, setInstr] = useState<string | null>(null)
  const inp = useRef<HTMLInputElement>(null)

  useEffect(() => {
    const show = () => { setOpen(true); setQ(''); setSel(0) }
    const key = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        setOpen(o => !o); setQ(''); setSel(0)
      }
    }
    window.addEventListener('keydown', key)
    window.addEventListener('flair:palette', show)
    return () => { window.removeEventListener('keydown', key); window.removeEventListener('flair:palette', show) }
  }, [])
  useEffect(() => { if (open) setTimeout(() => inp.current?.focus(), 0) }, [open])
  useEffect(() => { document.querySelector('.pal-row.on')?.scrollIntoView({ block: 'nearest' }) })

  if (!open && instr === null) return null

  const close = () => { setOpen(false); setInstr(null) }
  const convs: Conversation[] = W.__flairConvs || []
  const activeId: string = W.__flairActive || ''
  const active = convs.find(c => c.id === activeId)
  const ql = q.trim().toLowerCase()

  const cmds: Item[] = [
    { key: 'new', kind: 'action', label: 'New chat', run: () => { fire('flair:new'); close() } },
    { key: 'stop', kind: 'action', label: 'Stop generating', run: () => { fire('flair:stop'); close() } },
    { key: 'ins', kind: 'action', label: 'Custom instructions…', hint: getInstr() ? 'set' : 'empty', run: () => { setOpen(false); setInstr(getInstr()) } },
    { key: 'md', kind: 'export', label: 'Export this chat as Markdown', hint: active?.title || 'no active chat',
      run: () => { if (active) download(slug(active.title) + '.md', toMarkdown(active), 'text/markdown'); close() } },
    { key: 'json', kind: 'export', label: 'Export this chat as JSON', hint: active?.title || 'no active chat',
      run: () => { if (active) download(slug(active.title) + '.json', JSON.stringify(active, null, 2), 'application/json'); close() } },
    { key: 'all', kind: 'export', label: 'Export all chats as JSON', hint: `${convs.length} chats`,
      run: () => { download('flair2-chats.json', JSON.stringify(convs, null, 2), 'application/json'); close() } },
    { key: 'del', kind: 'action', label: 'Delete this chat', hint: active?.title || 'no active chat',
      run: () => { if (active && window.confirm(`Delete "${active.title}"?`)) fire('flair:delete', { id: active.id }); close() } },
  ]
  const snip = (c: Conversation) => {
    if (!ql) return `${c.messages.length} messages`
    for (const m of c.messages) {
      const t = m.content || ''
      const i = t.toLowerCase().indexOf(ql)
      if (i >= 0) return '…' + t.slice(Math.max(0, i - 30), i + 60).replace(/\s+/g, ' ') + '…'
    }
    return ''
  }
  const items: Item[] = cmds.filter(c => !ql || c.label.toLowerCase().includes(ql))
  for (const c of convs) {
    const hay = (c.title + ' ' + c.messages.map(m => m.content || '').join(' ')).toLowerCase()
    if (ql && !hay.includes(ql)) continue
    items.push({ key: 'c' + c.id, kind: 'chat', label: c.title, hint: snip(c), run: () => { fire('flair:select', { id: c.id }); close() } })
    if (items.length > 40) break
  }
  const cur = Math.min(sel, Math.max(0, items.length - 1))

  return (
    <div className="pal-back" onMouseDown={e => { if (e.target === e.currentTarget) close() }}>
      {instr !== null ? (
        <div className="pal pal-ins">
          <div className="pal-h mono">custom instructions · added to the system prompt on every turn</div>
          <textarea autoFocus value={instr} spellCheck={false} rows={9}
            placeholder="e.g. Prefer concise answers. I use Python 3.10 with numpy and matplotlib. Explain with units."
            onChange={e => setInstr(e.target.value)}
            onKeyDown={e => {
              if (e.key === 'Escape') close()
              if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { try { localStorage.setItem(INSTR_KEY, instr) } catch { /* quota */ } close() }
            }} />
          <div className="pal-f mono">
            <button className="ubtn" onClick={() => { try { localStorage.setItem(INSTR_KEY, instr) } catch { /* quota */ } close() }}>save</button>
            <button className="ubtn" onClick={close}>cancel</button>
            <span>Ctrl/Cmd+Enter saves</span>
          </div>
        </div>
      ) : (
        <div className="pal">
          <input ref={inp} value={q} placeholder="Search chats, or type an action…" spellCheck={false}
            onChange={e => { setQ(e.target.value); setSel(0) }}
            onKeyDown={e => {
              if (e.key === 'Escape') close()
              else if (e.key === 'ArrowDown') { e.preventDefault(); setSel(Math.min(cur + 1, items.length - 1)) }
              else if (e.key === 'ArrowUp') { e.preventDefault(); setSel(Math.max(cur - 1, 0)) }
              else if (e.key === 'Enter') { e.preventDefault(); items[cur]?.run() }
            }} />
          <div className="pal-list">
            {items.length === 0 && <div className="pal-empty mono">no matches</div>}
            {items.map((it, i) => (
              <button key={it.key} className={'pal-row' + (i === cur ? ' on' : '')} onMouseEnter={() => setSel(i)} onClick={it.run}>
                <span className="pal-k mono">{it.kind}</span>
                <span className="pal-l">{it.label}</span>
                <span className="pal-hint mono">{it.hint}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}
