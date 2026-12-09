import { useEffect, useRef, useState } from 'react'
import { copyText } from './lib'
import { loadAsset } from './store'

export interface Artifact {
  id: string; kind: 'html' | 'svg' | 'code' | 'image'; title: string
  body?: string; lang?: string; assetId?: string; mime?: string
}
interface PState { open: boolean; wide: boolean; tabs: Artifact[]; cur: string }
let st: PState = { open: false, wide: false, tabs: [], cur: '' }
const subs = new Set<() => void>()
function emit() {
  document.body.classList.toggle('has-panel', st.open)
  document.body.classList.toggle('panel-wide', st.open && st.wide)
  subs.forEach(f => f())
}
export function openArtifact(a: Artifact) {
  const i = st.tabs.findIndex(t => t.id === a.id)
  const tabs = i >= 0 ? st.tabs.map((t, k) => (k === i ? a : t)) : [...st.tabs, a].slice(-8)
  st = { ...st, open: true, tabs, cur: a.id }
  emit()
}
function closePanel() { st = { ...st, open: false }; emit() }
function toggleWide() { st = { ...st, wide: !st.wide }; emit() }
function selectTab(id: string) { st = { ...st, cur: id }; emit() }
function usePanel() {
  const [, bump] = useState(0)
  useEffect(() => {
    const f = () => bump(n => n + 1)
    subs.add(f)
    return () => { subs.delete(f) }
  }, [])
  return st
}

function kindOf(lang: string, code: string, n: number): Artifact['kind'] | null {
  if (lang === 'html' || lang === 'htm') return 'html'
  if (lang === 'svg') return 'svg'
  if ((lang === 'xml' || lang === '') && /^\s*<svg[\s>]/i.test(code)) return 'svg'
  if (lang === '' && /^\s*(<!doctype html|<html[\s>])/i.test(code)) return 'html'
  if (['python', 'py', 'text', 'txt', 'output', 'console', 'bash', 'sh', 'shell', 'json'].includes(lang)) return null
  if (lang && n >= 30) return 'code'
  return null
}
function titleOf(kind: string, lang: string, code: string, n: number) {
  if (kind === 'html') {
    const t = /<title[^>]*>([^<]{1,60})<\/title>/i.exec(code) || /<h1[^>]*>([^<]{1,60})<\/h1>/i.exec(code)
    return t ? t[1].trim() : 'web page'
  }
  if (kind === 'svg') return 'drawing'
  return `${lang} · ${n} lines`
}
export function splitArtifacts(src: string, mid: string, final: boolean) {
  const lines = src.split('\n')
  const out: string[] = []
  const arts: Artifact[] = []
  let pending: { kind: string; lines: number } | null = null
  let n = 0
  let i = 0
  while (i < lines.length) {
    const m = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/.exec(lines[i])
    if (!m) { out.push(lines[i]); i++; continue }
    const fence = m[1]
    const lang = m[2].toLowerCase()
    const close = new RegExp('^\\s{0,3}' + fence[0] + '{' + fence.length + ',}\\s*$')
    let j = i + 1
    const body: string[] = []
    while (j < lines.length && !close.test(lines[j])) { body.push(lines[j]); j++ }
    const closed = j < lines.length
    const code = body.join('\n')
    const kind = kindOf(lang, code, body.length)
    if (!kind) {
      for (let k = i; k <= Math.min(j, lines.length - 1); k++) out.push(lines[k])
      i = j + 1
      continue
    }
    if (!closed && !final) { pending = { kind, lines: body.length }; break }
    arts.push({ id: `${mid}:${n++}`, kind, lang, body: code, title: titleOf(kind, lang, code, body.length) })
    out.push('')
    i = j + 1
  }
  return { text: out.join('\n'), arts, pending }
}
export function collectArtifacts(m: { id: string; content?: string; runs?: Record<number, any> }, final: boolean) {
  const sp = splitArtifacts(m.content || '', m.id, final)
  const arts: Artifact[] = [...sp.arts]
  for (const [i, r] of Object.entries(m.runs || {}))
    for (const f of (r as any)?.files || [])
      if (f.mime && String(f.mime).startsWith('image/'))
        arts.push({ id: `${m.id}:run${i}:${f.name}`, kind: 'image', title: f.name, assetId: f.assetId, mime: f.mime })
  return { text: sp.text, arts, pending: sp.pending }
}

const SHIM =
  '<script>(function(){function mk(){var d={};return{getItem:function(k){return k in d?d[k]:null},setItem:function(k,v){d[k]=String(v)},removeItem:function(k){delete d[k]},clear:function(){d={}},key:function(i){return Object.keys(d)[i]||null},get length(){return Object.keys(d).length}}}' +
  'try{window.localStorage.getItem("x")}catch(e){try{Object.defineProperty(window,"localStorage",{value:mk()});Object.defineProperty(window,"sessionStorage",{value:mk()})}catch(_){}}})()' + '</scr' + 'ipt>'
function buildDoc(src: string) {
  if (/<head[^>]*>/i.test(src)) return src.replace(/<head[^>]*>/i, m => m + SHIM)
  if (/<html[^>]*>/i.test(src)) return src.replace(/<html[^>]*>/i, m => m + SHIM)
  return SHIM + src
}
const svgDoc = (s: string) =>
  '<!doctype html><meta charset="utf-8"><body style="margin:0;height:100vh;display:grid;place-items:center;background:#fff"><style>svg{max-width:96vw;max-height:96vh;height:auto}</style>' + s

const label = (a: Artifact) => (a.kind === 'html' ? 'page' : a.kind === 'image' ? 'figure' : a.kind === 'code' ? a.lang || 'code' : a.kind)


function scriptString(s: string) {
  return JSON.stringify(s)
    .replace(/</g, '\\u003c')
    .replace(/\u2028/g, '\\u2028')
    .replace(/\u2029/g, '\\u2029')
}
function escapeTitle(s: string) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;')
}
function standaloneDocument(a: Artifact, img: string) {
  const head = `<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escapeTitle(a.title)}</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;width:100%;height:100%;background:#fff}
#stage{display:block;width:100%;height:100%;border:0;background:#fff}
#preview{display:block;width:100%;height:100%;object-fit:contain}
body.code{background:#171717;color:#f5f5f5}
body.code pre{margin:0;padding:24px;min-height:100%;overflow:auto;white-space:pre-wrap;
overflow-wrap:anywhere;font:14px/1.55 ui-monospace,SFMono-Regular,monospace}
</style></head>`

  if (a.kind === 'html' || a.kind === 'svg') {
    const inner = a.kind === 'html' ? buildDoc(a.body || '') : svgDoc(a.body || '')
    return `${head}<body style="overflow:hidden">
<iframe id="stage" title="${escapeTitle(a.title)}"
 sandbox="allow-scripts allow-pointer-lock allow-modals allow-forms"
 allow="fullscreen" allowfullscreen></iframe>
<script>document.getElementById('stage').srcdoc=${scriptString(inner)};</script>
</body></html>`
  }

  if (a.kind === 'image') {
    return `${head}<body style="overflow:hidden">
<img id="preview" alt="${escapeTitle(a.title)}">
<script>document.getElementById('preview').src=${scriptString(img)};</script>
</body></html>`
  }

  return `${head}<body class="code"><pre id="source"></pre>
<script>document.getElementById('source').textContent=${scriptString(a.body || '')};</script>
</body></html>`
}
function openStandalone(a: Artifact, img: string) {
  const page = standaloneDocument(a, img)
  const url = URL.createObjectURL(new Blob([page], { type: 'text/html;charset=utf-8' }))
  // The click on the button is the user gesture that allows the browser to open a tab.
  // noopener/noreferrer prevent the new tab from controlling the Flair2 tab.
  window.open(url, '_blank', 'noopener,noreferrer')
}

function Viewer({ a }: { a: Artifact }) {
  const [mode, setMode] = useState<'view' | 'src'>(a.kind === 'code' ? 'src' : 'view')
  const [key, setKey] = useState(0)
  const [img, setImg] = useState('')
  const [copied, setCopied] = useState(false)
  const frame = useRef<HTMLIFrameElement>(null)
  useEffect(() => { setMode(a.kind === 'code' ? 'src' : 'view') }, [a.id, a.kind])
  useEffect(() => {
    let on = true
    setImg('')
    if (a.kind === 'image' && a.assetId)
      Promise.resolve(loadAsset(a.assetId)).then((u: any) => { if (on) setImg(u || '') }).catch(() => {})
    return () => { on = false }
  }, [a.id, a.assetId, a.kind])
  const doc = a.kind === 'html' ? buildDoc(a.body || '') : a.kind === 'svg' ? svgDoc(a.body || '') : ''
  const copy = () => { if (copyText(a.body || '')) { setCopied(true); setTimeout(() => setCopied(false), 1200) } }
  const download = () => {
    const el = document.createElement('a')
    if (a.kind === 'image') { el.href = img; el.download = a.title }
    else {
      const ext = a.kind === 'code' ? a.lang || 'txt' : a.kind
      el.href = URL.createObjectURL(new Blob([a.body || ''], { type: 'text/plain' }))
      el.download = (a.title.replace(/[^\w.-]+/g, '_') || 'artifact') + '.' + ext
    }
    document.body.appendChild(el); el.click(); el.remove()
  }
  const live = a.kind === 'html' || a.kind === 'svg'
  return (
    <>
      <div className="artp-bar mono">
        <span className="artp-title">{a.title}</span>
        <span className="grow" />
        {live && <button className={'abtn' + (mode === 'view' ? ' on' : '')} onClick={() => setMode('view')}>{a.kind === 'html' ? 'play' : 'view'}</button>}
        {live && <button className={'abtn' + (mode === 'src' ? ' on' : '')} onClick={() => setMode('src')}>source</button>}
        {live && mode === 'view' && a.kind === 'html' && <button className="abtn" onClick={() => setKey(k => k + 1)}>reload</button>}
        <button className="abtn" disabled={a.kind === 'image' && !img}
          title="Open a standalone full-page tab; allow pop-ups if your browser blocks it"
          onClick={() => openStandalone(a, img)}>new tab ↗</button>
        {live && mode === 'view' && <button className="abtn" onClick={() => frame.current?.requestFullscreen?.()}>fullscreen</button>}
        {a.kind !== 'image' && <button className="abtn" onClick={copy}>{copied ? 'copied' : 'copy'}</button>}
        <button className="abtn" onClick={download}>download</button>
      </div>
      <div className="artp-body">
        {live && mode === 'view' && (
          <iframe key={key} ref={frame} title={a.title} className="artp-frame" srcDoc={doc}
            sandbox="allow-scripts allow-pointer-lock allow-modals allow-forms"
            allow="fullscreen" allowFullScreen
            onLoad={() => { try { frame.current?.contentWindow?.focus() } catch { /* ignore */ } }} />
        )}
        {(a.kind === 'code' || (live && mode === 'src')) && <pre className="art-src mono">{a.body}</pre>}
        {a.kind === 'image' && (img ? <img className="art-img" src={img} alt={a.title} /> : <div className="art-src mono">loading…</div>)}
      </div>
    </>
  )
}

export function ArtifactPanel() {
  const s = usePanel()
  if (!s.open) return null
  const a = s.tabs.find(t => t.id === s.cur) || s.tabs[s.tabs.length - 1]
  if (!a) return null
  return (
    <aside className="artp">
      <div className="artp-tabs mono">
        {s.tabs.map(t => (
          <button key={t.id} className={'artp-tab' + (t.id === a.id ? ' on' : '')} title={t.title} onClick={() => selectTab(t.id)}>
            {label(t)} · {t.title}
          </button>
        ))}
        <span className="grow" />
        <button className="abtn" onClick={toggleWide}>{s.wide ? 'narrow' : 'wide'}</button>
        <button className="abtn" onClick={closePanel}>close ✕</button>
      </div>
      <Viewer a={a} />
    </aside>
  )
}

export function ArtifactCards({ arts, pending }: { arts: Artifact[]; pending: { kind: string; lines: number } | null }) {
  const s = usePanel()
  if (!arts.length && !pending) return null
  return (
    <div className="artc-list">
      {arts.map(a => (
        <button key={a.id} className={'artc' + (s.open && s.cur === a.id ? ' on' : '')} onClick={() => openArtifact(a)}>
          <span className="artc-k mono">{label(a)}</span>
          <span className="artc-t">{a.title}</span>
          <span className="artc-a mono">{s.open && s.cur === a.id ? 'showing' : a.kind === 'html' ? 'open ▸ play' : 'open ▸'}</span>
        </button>
      ))}
      {pending && (
        <div className="artc pend">
          <span className="artc-k mono">{pending.kind}</span>
          <span className="artc-t">writing… {pending.lines} lines</span>
        </div>
      )}
    </div>
  )
}
