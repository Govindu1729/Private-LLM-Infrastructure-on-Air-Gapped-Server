import { useEffect, useRef, useState } from 'react'
import type { ClipboardEvent, KeyboardEvent } from 'react'
import type { Attachment } from './lib'
import { fmtDur } from './lib'
import { toAttachments } from './prep'
import { AttachmentStrip } from './Media'
import { Icon } from './Icons'

const PHASE = { wait: 'waiting', think: 'reasoning', answer: 'writing' } as const

export function ChatComposer({ draft, setDraft, busy, live, onSend, onStop, settings, visionOff }: any) {
  const [atts, setAtts] = useState<Attachment[]>([])
  const [note, setNote] = useState('')
  const [working, setWorking] = useState(false)
  const [drag, setDrag] = useState(false)
  const [, tick] = useState(0)
  const ta = useRef<HTMLTextAreaElement>(null)
  const file = useRef<HTMLInputElement>(null)
  const sRef = useRef(settings)
  sRef.current = settings

  const add = async (files: File[]) => {
    if (!files.length || working) return
    setWorking(true); setNote('')
    const s = sRef.current
    let last = ''
    try {
      const got = await toAttachments(files, { imgSide: s.imgSide, frames: s.frames, frameSide: s.frameSide },
        (m: string) => { last = m; setNote(m) })
      setAtts(a => [...a, ...got])
      setNote(got.length === files.length ? '' : last)
    } catch (e: any) {
      setNote(String(e?.message || e))
    } finally {
      setWorking(false)
    }
  }

  useEffect(() => {
    let depth = 0
    const has = (e: DragEvent) => Array.from(e.dataTransfer?.types || []).includes('Files')
    const reset = () => { depth = 0; setDrag(false) }
    const enter = (e: DragEvent) => { if (has(e)) { depth++; setDrag(true); e.preventDefault() } }
    const over = (e: DragEvent) => { if (has(e)) e.preventDefault() }
    const leave = (e: DragEvent) => { if (has(e)) { depth = Math.max(0, depth - 1); if (!depth) setDrag(false) } }
    const drop = (e: DragEvent) => { if (!has(e)) return; e.preventDefault(); reset(); void add(Array.from(e.dataTransfer!.files)) }
    window.addEventListener('dragenter', enter); window.addEventListener('dragover', over)
    window.addEventListener('dragleave', leave); window.addEventListener('drop', drop)
    window.addEventListener('dragend', reset); window.addEventListener('blur', reset)
    return () => {
      window.removeEventListener('dragenter', enter); window.removeEventListener('dragover', over)
      window.removeEventListener('dragleave', leave); window.removeEventListener('drop', drop)
      window.removeEventListener('dragend', reset); window.removeEventListener('blur', reset)
    }
  })

  useEffect(() => {
    const el = ta.current
    if (!el) return
    el.style.height = '0px'
    el.style.height = Math.min(el.scrollHeight, 220) + 'px'
  }, [draft])

  useEffect(() => {
    if (!live) return
    const id = setInterval(() => tick(n => n + 1), 250)
    return () => clearInterval(id)
  }, [live])

  const hasInput = !!String(draft || '').trim() || atts.length > 0
  const canSend = !busy && !working && hasInput

  const submit = async () => {
    if (busy || working) return
    const text = String(draft || '').trim()
    if (!text && !atts.length) return
    const a = atts
    setDraft(''); setAtts([]); setNote('')
    try { await onSend(text, a) } catch (e) { console.error(e); setDraft(text); setAtts(a) }
  }

  const onKey = (e: KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey && !(e.nativeEvent as any).isComposing) { e.preventDefault(); void submit() }
    if (e.key === 'Escape' && busy) onStop()
  }
  const onPaste = (e: ClipboardEvent) => {
    const fs = Array.from(e.clipboardData?.files || [])
    if (fs.length) { e.preventDefault(); void add(fs) }
  }

  return (
    <div className="composer">
      {drag && <div className="drop">drop to attach</div>}
      <div className="cwrap">
        {!!atts.length && (
          <div className="cpp">
            <AttachmentStrip items={atts} onRemove={(id: string) => setAtts(a => a.filter(x => x.id !== id))} />
          </div>
        )}
        <textarea ref={ta} className="ta" rows={1} value={draft} spellCheck={false} autoFocus
          placeholder="Message Qwen — ⏎ to send, ⇧⏎ for a new line. Paste, drop or attach files for vision."
          onChange={e => setDraft(e.target.value)} onKeyDown={onKey} onPaste={onPaste} />
        <div className="cbar">
          <button type="button" className="iconbtn" title="attach files" disabled={working} onClick={() => file.current?.click()}>
            <Icon name="clip" />
          </button>
          <input ref={file} type="file" multiple hidden
            accept="image/*,video/*,text/*,.csv,.tsv,.json,.md,.py,.log"
            onChange={e => { void add(Array.from(e.target.files || [])); e.currentTarget.value = '' }} />
          {working && <span className="eq"><i /><i /><i /></span>}
          {note && <span className="note mono">{note}</span>}
          {!working && !note && visionOff && !atts.length && (
            <span className="note mono">no vision on this server — attachments go as filenames</span>
          )}
          <span className="grow" />
          {live && (
            <span className="livemono mono">
              <span className="eq"><i /><i /><i /></span>
              {PHASE[live.phase as keyof typeof PHASE]} · {fmtDur(Date.now() - live.startedAt)}
              {live.tokens > 0 && <> · {live.tokens} tok</>}
              {live.tps > 0 && <> · {live.tps.toFixed(0)}/s</>}
            </span>
          )}
          {busy
            ? <button type="button" className="send stop" title="stop (Esc)" onClick={onStop}><Icon name="stop" size={12} />stop</button>
            : <button type="button" className={'send' + (canSend ? ' ready' : '')} title="send (⏎)" disabled={!canSend} onClick={() => void submit()}><Icon name="send" size={15} /></button>}
        </div>
      </div>
      <div className="footline mono">local · air-gapped · nothing leaves this server</div>
    </div>
  )
}

export default ChatComposer
