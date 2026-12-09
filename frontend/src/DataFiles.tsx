import { useEffect, useRef, useState } from 'react'

export interface DataFile { name: string; path: string; size: number; kind: string; summary: string; on: boolean }
const KEY = 'flair2.datafiles'
const NKEY = 'flair2.native'
const EXT = /\.(csv|tsv|xlsx|xlsm|xls|pdf)$/i
const MAX = 60 * 1024 * 1024

function loadList(): DataFile[] {
  try {
    const a = JSON.parse(localStorage.getItem(KEY) || '[]')
    return Array.isArray(a) ? a.filter((f: any) => f && typeof f.name === 'string' && typeof f.path === 'string') : []
  } catch { return [] }
}
let files: DataFile[] = loadList()
let msg = ''
const subs = new Set<() => void>()
const notify = () => subs.forEach(f => f())
function save() { try { localStorage.setItem(KEY, JSON.stringify(files)) } catch { /* quota */ } notify() }
const fmtSize = (n: number) => (n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB')

export const isNative = () => { try { return localStorage.getItem(NKEY) !== '0' } catch { return true } }
function setNative(v: boolean) { try { localStorage.setItem(NKEY, v ? '1' : '0') } catch { /* ignore */ } notify() }

export function dataContext(): string {
  const on = files.filter(f => f.on).slice(0, 6)
  if (!on.length) return ''
  const body = on.map(f => `### ${f.name} (${f.kind}, ${fmtSize(f.size)})\npath: ${f.path}\n${(f.summary || '').slice(0, 2400)}`).join('\n\n')
  return 'Data files uploaded by the user. They are readable from Python in the sandbox at these exact paths. Inspect the data in code before analysing it and never guess column names.\n\n' + body
}

async function upload(list: File[]) {
  for (const f of list) {
    if (f.size > MAX) { msg = `${f.name}: over 60 MB`; notify(); continue }
    msg = `uploading ${f.name}…`; notify()
    try {
      const r = await fetch('/api/files/' + encodeURIComponent(f.name), { method: 'PUT', body: f })
      const j: any = await r.json().catch(() => ({}))
      if (!r.ok || !j.ok) { msg = `${f.name}: ${j.error || j.detail || 'HTTP ' + r.status}`; notify(); continue }
      files = [...files.filter(x => x.name !== j.name),
        { name: j.name, path: j.path, size: j.size, kind: j.kind, summary: j.summary || '', on: true }]
      msg = j.warn ? `${j.name}: saved, but ${j.warn}` : ''
      save()
    } catch (e: any) { msg = `${f.name}: ${e.message || e}`; notify() }
  }
}
function remove(f: DataFile) {
  fetch('/api/files/' + encodeURIComponent(f.name), { method: 'DELETE' }).catch(() => {})
  files = files.filter(x => x.name !== f.name)
  save()
}

export function DataTray() {
  const [, bump] = useState(0)
  const input = useRef<HTMLInputElement>(null)
  useEffect(() => {
    const f = () => bump(n => n + 1)
    subs.add(f)
    const hasFiles = (e: DragEvent) => !!e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')
    const over = (e: DragEvent) => { if (hasFiles(e)) e.preventDefault() }
    const drop = (e: DragEvent) => {
      const all = Array.from(e.dataTransfer?.files || [])
      const data = all.filter(x => EXT.test(x.name))
      if (!data.length) return
      e.preventDefault(); e.stopImmediatePropagation()
      if (all.length > data.length) { msg = `${all.length - data.length} non-data file(s) ignored: attach images with the paperclip`; notify() }
      void upload(data)
    }
    window.addEventListener('dragover', over, true)
    window.addEventListener('drop', drop, true)
    return () => { subs.delete(f); window.removeEventListener('dragover', over, true); window.removeEventListener('drop', drop, true) }
  }, [])
  const native = isNative()
  return (
    <div className="dt mono">
      <div className="dt-row">
        <button className="dt-b" onClick={() => setNative(!native)}
          title="native: the model calls run_python as a real tool. fences: older mode, code blocks are parsed from text">
          tools: {native ? 'native' : 'fences'}
        </button>
        <button className="dt-b" onClick={() => input.current?.click()} title="CSV, Excel or PDF: stored on the server, readable from Python">+ data</button>
        <input ref={input} type="file" multiple hidden accept=".csv,.tsv,.xlsx,.xlsm,.xls,.pdf"
          onChange={e => { const l = Array.from(e.target.files || []); e.target.value = ''; if (l.length) void upload(l) }} />
      </div>
      {files.map(f => (
        <span key={f.name} className={'dt-chip' + (f.on ? ' on' : '')}>
          <button onClick={() => { files = files.map(x => x.name === f.name ? { ...x, on: !x.on } : x); save() }}
            title={f.on ? 'in context: click to exclude' : 'excluded: click to include'}>
            {f.kind} · {f.name} · {fmtSize(f.size)}
          </button>
          <button onClick={() => remove(f)} title="remove">×</button>
        </span>
      ))}
      {msg && <div className="dt-msg">{msg}</div>}
    </div>
  )
}
