import { useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import type { RunResult } from './lib'
import { CopyButton, Icon } from './Icons'
import { RunOutput } from './Media'

type CodeB = { t: 'code'; lang: string; code: string; open: boolean }
type Block =
  | CodeB
  | { t: 'h'; n: number; text: string }
  | { t: 'p'; text: string }
  | { t: 'list'; ordered: boolean; items: { text: string; depth: number }[] }
  | { t: 'quote'; text: string }
  | { t: 'hr' }
  | { t: 'table'; head: string[]; rows: string[][] }

export const PY = new Set(['python', 'py', 'python3'])
const cells = (l: string) => l.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim())
const SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/
const LI = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/

function parse(src: string): Block[] {
  const L = src.replace(/\r/g, '').split('\n')
  const out: Block[] = []
  let i = 0
  while (i < L.length) {
    const l = L[i]
    const f = l.match(/^\s*`{3,}\s*([\w+-]*)/)
    if (f) {
      const buf: string[] = []
      let closed = false
      i++
      while (i < L.length) {
        if (/^\s*`{3,}\s*$/.test(L[i])) { closed = true; i++; break }
        buf.push(L[i]); i++
      }
      out.push({ t: 'code', lang: (f[1] || '').toLowerCase(), code: buf.join('\n'), open: !closed })
      continue
    }
    if (!l.trim()) { i++; continue }
    const h = l.match(/^(#{1,4})\s+(.*)$/)
    if (h) { out.push({ t: 'h', n: h[1].length, text: h[2] }); i++; continue }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(l)) { out.push({ t: 'hr' }); i++; continue }
    if (/^\s*>/.test(l)) {
      const b: string[] = []
      while (i < L.length && /^\s*>/.test(L[i])) { b.push(L[i].replace(/^\s*>\s?/, '')); i++ }
      out.push({ t: 'quote', text: b.join('\n') })
      continue
    }
    if (l.includes('|') && i + 1 < L.length && SEP.test(L[i + 1]) && L[i + 1].includes('-')) {
      const head = cells(l)
      i += 2
      const rows: string[][] = []
      while (i < L.length && L[i].trim() && L[i].includes('|')) { rows.push(cells(L[i])); i++ }
      out.push({ t: 'table', head, rows })
      continue
    }
    const li = l.match(LI)
    if (li) {
      const ordered = /\d/.test(li[2])
      const items: { text: string; depth: number }[] = []
      while (i < L.length) {
        const m = L[i].match(LI)
        if (m) {
          items.push({ text: m[3], depth: Math.min(3, Math.floor(m[1].replace(/\t/g, '  ').length / 2)) })
          i++
        } else if (items.length && /^\s{2,}\S/.test(L[i]) && !/^\s*`{3,}/.test(L[i])) {
          items[items.length - 1].text += '\n' + L[i].trim(); i++
        } else break
      }
      out.push({ t: 'list', ordered, items })
      continue
    }
    const buf: string[] = []
    while (i < L.length && L[i].trim() && !/^\s*`{3,}/.test(L[i]) && !/^#{1,4}\s/.test(L[i]) && !/^\s*>/.test(L[i]) && !LI.test(L[i])) {
      buf.push(L[i]); i++
    }
    if (!buf.length) { buf.push(l); i++ }
    out.push({ t: 'p', text: buf.join('\n') })
  }
  return out
}

export function extractPython(text: string): { code: string; open: boolean }[] {
  return parse(text).flatMap(b => (b.t === 'code' && PY.has(b.lang) ? [{ code: b.code, open: b.open }] : []))
}

const INL = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\s][^*\n]*\*|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\)|https?:\/\/[^\s<)]+)/g
function inline(s: string): ReactNode[] {
  return s.split(INL).map((p, i) => {
    if (i % 2 === 0) return p
    if (p[0] === '`') return <code key={i}>{p.slice(1, -1)}</code>
    if (p.startsWith('**')) return <strong key={i}>{p.slice(2, -2)}</strong>
    if (p[0] === '*') return <em key={i}>{p.slice(1, -1)}</em>
    const m = p.match(/^\[([^\]]+)\]\((.+)\)$/)
    if (m) return <a key={i} href={m[2]} target="_blank" rel="noreferrer noopener">{m[1]}</a>
    return <a key={i} href={p} target="_blank" rel="noreferrer noopener">{p}</a>
  })
}

const HL = new Set(['python', 'py', 'python3', 'js', 'javascript', 'ts', 'typescript', 'tsx', 'jsx', 'c', 'cpp', 'java', 'rust', 'go', 'bash', 'sh', 'shell'])
const KW = new Set('def class return if elif else for while in not and or is import from as with try except finally raise lambda yield pass break continue None True False async await function const let var new this typeof null undefined true false fn pub use struct impl match int float double char void static public private echo'.split(' '))
const TOK = /(#.*|\/\/.*|\/\*[\s\S]*?\*\/)|("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(\b\d[\d_.]*(?:e[+-]?\d+)?\b)|(\b[A-Za-z_]\w*\b)/g
function highlight(code: string, lang: string): ReactNode {
  if (!HL.has(lang)) return code
  const out: ReactNode[] = []
  let last = 0, k = 0
  let m: RegExpExecArray | null
  TOK.lastIndex = 0
  while ((m = TOK.exec(code))) {
    if (m.index > last) out.push(code.slice(last, m.index))
    const cls = m[1] ? 'c' : m[2] ? 's' : m[3] ? 'n' : KW.has(m[4]) ? 'k' : ''
    out.push(cls ? <span key={k++} className={'tk-' + cls}>{m[0]}</span> : m[0])
    last = m.index + m[0].length
  }
  out.push(code.slice(last))
  return out
}

export interface RunApi {
  results: Record<number, RunResult>
  exec: (idx: number, code: string) => void
  send: (idx: number) => void
  busy: boolean
}

function Preview({ lang, code }: { lang: string; code: string }) {
  if (lang === 'svg') {
    const s = code.includes('xmlns') ? code : code.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"')
    return <div className="preview"><img alt="svg" src={'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(s)} /></div>
  }
  return <iframe className="preview html" sandbox="allow-scripts" srcDoc={code} title="html preview" />
}

function CodeBlock({ b, pyIdx, run }: { b: CodeB; pyIdx: number; run?: RunApi }) {
  const lang = b.lang === 'xml' && /<svg[\s>]/.test(b.code) ? 'svg' : b.lang
  const renderable = !b.open && (lang === 'svg' || lang === 'html')
  const [src, setSrc] = useState(false)
  const isPy = PY.has(lang)
  const res = isPy ? run?.results[pyIdx] : undefined
  const hl = useMemo(() => highlight(b.code, lang), [b.code, lang])
  return (
    <figure className="code">
      <figcaption>
        <span className="lang">{lang || 'text'}</span><span className="grow" />
        {renderable && <button type="button" className="tb" onClick={() => setSrc(v => !v)}>{src ? 'preview' : 'source'}</button>}
        {isPy && !b.open && run && (
          <button type="button" className="tb run" disabled={!!res?.running} onClick={() => run.exec(pyIdx, b.code)}>
            <Icon name="play" size={11} />{res?.running ? 'running' : res ? 'run again' : 'run'}
          </button>
        )}
        <CopyButton text={b.code} />
      </figcaption>
      {renderable && !src ? <Preview lang={lang} code={b.code} /> : <pre><code>{hl}</code></pre>}
      {res && <RunOutput res={res} onSend={run && !run.busy ? () => run.send(pyIdx) : undefined} />}
    </figure>
  )
}

export function Markdown({ text, streaming, run }: { text: string; streaming?: boolean; run?: RunApi }) {
  const blocks = useMemo(() => parse(text), [text])
  let py = -1
  const lastP = !!streaming && blocks.length > 0 && blocks[blocks.length - 1].t === 'p'
  const caret = <span className="caret" />
  return (
    <div className="md">
      {blocks.map((b, i) => {
        const tail = lastP && i === blocks.length - 1 ? caret : null
        switch (b.t) {
          case 'code': { if (PY.has(b.lang)) py++; return <CodeBlock key={i} b={b} pyIdx={py} run={run} /> }
          case 'h': { const H = ('h' + Math.min(b.n + 1, 5)) as any; return <H key={i}>{inline(b.text)}</H> }
          case 'p': return <p key={i}>{inline(b.text)}{tail}</p>
          case 'list': {
            const T = (b.ordered ? 'ol' : 'ul') as any
            return <T key={i}>{b.items.map((it, j) => <li key={j} style={it.depth ? { marginLeft: it.depth * 18 } : undefined}>{inline(it.text)}</li>)}</T>
          }
          case 'quote': return <blockquote key={i}>{inline(b.text)}</blockquote>
          case 'hr': return <hr key={i} />
          case 'table': return (
            <div className="tw" key={i}><table>
              <thead><tr>{b.head.map((c, j) => <th key={j}>{inline(c)}</th>)}</tr></thead>
              <tbody>{b.rows.map((r, j) => <tr key={j}>{r.map((c, k) => <td key={k}>{inline(c)}</td>)}</tr>)}</tbody>
            </table></div>
          )
        }
        return null
      })}
      {streaming && !lastP && caret}
    </div>
  )
}
