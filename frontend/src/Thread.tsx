import { useEffect, useMemo, useRef, useState } from 'react'
import type { Message } from './lib'
import { fmtDur } from './lib'
import { Markdown } from './Markdown'
import { AttachmentStrip } from './Media'
import { CopyButton, Icon } from './Icons'
import { ArtifactCards, ArtifactPanel, collectArtifacts, openArtifact } from './Artifacts'
import { CtxMeter, Palette } from './Palette'
import { DataTray } from './DataFiles'

const TESTS: [string, string][] = [
  ['reason', 'A bat and a ball cost $1.10 together; the bat costs $1.00 more than the ball. Think it through, then give the price of the ball.'],
  ['math', 'Solve x³ − 6x² + 11x − 6 = 0 and verify the roots numerically in Python.'],
  ['plot', 'Plot sin(x), cos(x) and sin(x)+cos(x) on [0, 4π] with a legend, grid and labelled axes.'],
  ['plot 3d', 'Make a 3D surface plot of z = sin(√(x²+y²)) and, next to it, a filled contour plot of the same function.'],
  ['stats', 'Simulate 10,000 rolls of two dice, plot the histogram of the sums and overlay the theoretical distribution.'],
  ['symbolic', 'Use sympy to integrate x²·eˣ, differentiate the result back, and show both steps.'],
  ['svg', 'Draw an SVG logo for a lab called Flair2: a minimal geometric mark with the name beneath it.'],
  ['html', 'Build a self-contained HTML canvas animation of a double pendulum with a fading trail.'],
  ['animation', 'Create an animated GIF of a damped spring oscillating, using matplotlib FuncAnimation and PillowWriter, and save it.'],
  ['code', 'Write a Python function that returns the longest palindromic substring, add tests, and run them.'],
  ['image +', 'Describe this image in detail, then transcribe any text that appears in it.'],
  ['chart +', 'Extract the data from this chart into a table, then re-plot it with matplotlib.'],
  ['video +', 'Summarise what happens in this video, frame by frame, then say what changed between the first and last frame.'],
  ['file +', 'Summarise this file, then list any bugs or inconsistencies you find.'],
  ['data +', 'Profile the uploaded CSV or Excel file: shape, dtypes, missing values. Then plot the most interesting relationship and say what it shows. (use + data first)'],
  ['pdf +', 'Summarise the uploaded PDF in 5 bullets and list every number it reports. (use + data first)'],
]

function Caps({ caps }: { caps: any }) {
  if (!caps) return <div className="caps mono">probing backend…</div>
  const v = caps.vision?.qwen4
  const libs = caps.exec?.libs || {}
  return (
    <div className="caps mono">
      <span className={v === false ? 'bad' : v ? 'good' : ''}>vision {v === false ? '✗' : v ? '✓' : '?'}</span>
      <span className={caps.n_ctx && caps.n_ctx < 16384 ? 'warn' : ''}>ctx {caps.n_ctx ?? '?'}</span>
      {Object.entries(libs).map(([k, ok]) => <span key={k} className={ok ? 'good' : 'bad'}>{k} {ok ? '✓' : '✗'}</span>)}
      <span className={caps.exec?.ffmpeg ? 'good' : ''}>ffmpeg {caps.exec?.ffmpeg ? '✓' : '–'}</span>
      <span>sandbox net {caps.exec?.net_isolated ? 'off' : 'ON'}</span>
    </div>
  )
}

function Bench({ caps, onPick }: { caps: any; onPick: (t: string) => void }) {
  return (
    <div className="bench">
      <h1>Test bench</h1>
      <p>Click a row to load its prompt. Rows marked + need an attachment first (paste, drop or use the paperclip; data files go through + data).</p>
      <Caps caps={caps} />
      <div className="tests">
        {TESTS.map(([tag, text]) => (
          <button key={tag} className="test" onClick={() => onPick(text)}>
            <span className="tag mono">{tag}</span><span>{text}</span>
          </button>
        ))}
      </div>
    </div>
  )
}

function Reasoning({ m }: { m: Message }) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  const live = !!m.streaming && !m.content
  useEffect(() => { if (live && box.current) box.current.scrollTop = box.current.scrollHeight }, [m.reasoning, live])
  return (
    <div className={'rz' + (live ? ' live' : '')}>
      <button className="rz-h mono" onClick={() => setOpen(v => !v)}>
        {live
          ? <span className="eq"><i /><i /><i /></span>
          : <span className={'chev' + (open ? ' open' : '')}><Icon name="chev" size={12} /></span>}
        <span>{live ? 'reasoning' : 'reasoned'} · {fmtDur(m.thinkMs || 0)}</span>
      </button>
      {(open || live) && <div className={'rz-box mono' + (live ? ' fade' : '')} ref={box}>{m.reasoning}</div>}
    </div>
  )
}

function UserTurn({ m, t, busy }: any) {
  const [editing, setEditing] = useState(false)
  const [text, setText] = useState<string>(m.content || '')
  const ta = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    const el = ta.current
    if (editing && el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length) }
  }, [editing])
  const save = () => {
    const v = text.trim()
    if (!v && !m.attachments?.length) return
    setEditing(false)
    window.dispatchEvent(new CustomEvent('flair:edit', { detail: { id: m.id, text: v } }))
  }
  return (
    <div className="turn user">
      <div className="gut mono"><b>you</b><span>{t}</span></div>
      <div className="body">
        {!!m.attachments?.length && <AttachmentStrip items={m.attachments} />}
        {editing ? (
          <div className="ed-box">
            <textarea ref={ta} className="ed-ta" value={text} spellCheck={false}
              rows={Math.min(14, Math.max(3, text.split('\n').length + 1))}
              onChange={e => setText(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Escape') setEditing(false)
                else if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); save() }
              }} />
            <div className="ed-row2 mono">
              <button className="ed-btn" onClick={save}>save &amp; resend</button>
              <button className="ed-btn" onClick={() => setEditing(false)}>cancel</button>
              <span>Ctrl/Cmd+Enter saves · everything after this message is replaced</span>
            </div>
          </div>
        ) : (
          <>
            {m.content && <div className="utext">{m.content}</div>}
            <div className="ed-row mono">
              <button className="ed-btn" disabled={busy}
                title={busy ? 'wait for the current reply, or stop it' : 'edit this message and regenerate from here'}
                onClick={() => { setText(m.content || ''); setEditing(true) }}>edit</button>
              <CopyButton text={m.content || ''} />
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function Asst({ m, t, last, run, onRegenerate, onInspect }: any) {
  const final = !m.streaming
  const sp = useMemo(() => collectArtifacts(m, final), [m.id, m.content, m.runs, final])
  const was = useRef(!!m.streaming)
  useEffect(() => {
    if (m.streaming) { was.current = true; return }
    if (!was.current) return
    was.current = false
    const a = sp.arts.find(x => x.kind === 'html' || x.kind === 'svg')
    if (a) openArtifact(a)
  }, [m.streaming])
  const waiting = m.streaming && !m.content && !m.reasoning
  const s = m.stats
  const runApi = {
    results: m.runs || {},
    exec: (i: number, c: string) => run.exec(m.id, i, c),
    send: (i: number) => run.send(m.id, i),
    busy: run.busy,
  }
  return (
    <div className="turn asst">
      <div className="gut mono"><b>{m.model || 'model'}</b><span>{t}</span></div>
      <div className="body">
        {m.reasoning ? <Reasoning m={m} /> : null}
        {waiting
          ? <span className="caret" />
          : (sp.text.trim() || m.streaming) ? <Markdown text={sp.text} streaming={m.streaming} run={runApi} /> : null}
        <ArtifactCards arts={sp.arts} pending={sp.pending} />
        {m.error && <div className="errbox mono">{m.error}</div>}
        {!m.streaming && (
          <div className="foot mono">
            {m.stopped && <span className="warn">stopped</span>}
            {s?.ttft != null && <span>ttft {fmtDur(s.ttft)}</span>}
            {s?.tps != null && <span>{s.tps.toFixed(0)} tok/s</span>}
            {s?.tokens != null && <span>{s.tokens} tok</span>}
            {s?.totalMs != null && <span>{fmtDur(s.totalMs)}</span>}
            <span className="grow" />
            <span className="acts">
              <CopyButton text={m.content} />
              {last && <button className="ib sm" title="regenerate" onClick={onRegenerate}><Icon name="retry" size={13} /></button>}
              {m.runId && <button className="ib sm" title="run inspector" onClick={() => onInspect(m.runId)}><Icon name="pulse" size={13} /></button>}
            </span>
          </div>
        )}
      </div>
    </div>
  )
}

function Turn({ m, last, run, onRegenerate, onInspect }: any) {
  const t = new Date(m.createdAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
  if (m.synthetic)
    return (
      <div className="feed mono">
        <span>↳ execution output returned to model</span>
        {!!m.attachments?.length && <AttachmentStrip items={m.attachments} small />}
      </div>
    )
  if (m.role === 'user') return <UserTurn m={m} t={t} busy={run.busy} />
  return <Asst m={m} t={t} last={last} run={run} onRegenerate={onRegenerate} onInspect={onInspect} />
}

export function Thread({ conv, caps, onPick, run, onRegenerate, onInspect }: any) {
  const ref = useRef<HTMLDivElement>(null)
  const inner = useRef<HTMLDivElement>(null)
  const stuckRef = useRef(true)
  const [stuck, setStuck] = useState(true)
  const msgs: Message[] = conv?.messages ?? []
  const toBottom = () => { const el = ref.current; if (el) el.scrollTop = el.scrollHeight }
  const onScroll = () => {
    const el = ref.current!
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80
    stuckRef.current = near
    setStuck(near)
  }
  useEffect(() => {
    const el = inner.current
    if (!el) return
    const ro = new ResizeObserver(() => { if (stuckRef.current) toBottom() })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])
  useEffect(() => {
    const last = msgs[msgs.length - 1]
    if (!last || last.role === 'user') { stuckRef.current = true; setStuck(true); toBottom() }
  }, [msgs.length, conv?.id])
  const lastAsst = [...msgs].reverse().find(m => m.role === 'assistant')?.id
  return (
    <div className="wrap">
      <CtxMeter conv={conv} caps={caps} />
      <DataTray />
      <div className="thread" ref={ref} onScroll={onScroll}>
        <div className="tin" ref={inner}>
          {msgs.length === 0
            ? <Bench caps={caps} onPick={onPick} />
            : msgs.map(m => (
                <Turn key={m.id} m={m} last={m.id === lastAsst} run={run}
                  onRegenerate={onRegenerate} onInspect={onInspect} />
              ))}
        </div>
      </div>
      {!stuck && (
        <button className="jump mono"
          onClick={() => { ref.current?.scrollTo({ top: ref.current.scrollHeight, behavior: 'smooth' }) }}>
          <Icon name="down" size={13} /> latest
        </button>
      )}
      <ArtifactPanel />
      <Palette />
    </div>
  )
}
