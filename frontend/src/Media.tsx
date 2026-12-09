import { useState } from 'react'
import type { Attachment, RunFile, RunResult } from './lib'
import { fmtDur } from './lib'
import { useAsset } from './store'
import { Icon } from './Icons'

function Img({ id, alt }: { id: string; alt: string }) {
  const url = useAsset(id)
  const [z, setZ] = useState(false)
  if (!url) return <span className="ph" />
  return <img src={url} alt={alt} className={z ? 'zoomed' : ''} onClick={() => setZ(v => !v)} />
}

export function AttachmentStrip({ items, onRemove, small }: { items: Attachment[]; onRemove?: (id: string) => void; small?: boolean }) {
  return (
    <div className={'atts' + (small ? ' small' : '')}>
      {items.map(a => (
        <div className="att" key={a.id}>
          {a.kind === 'image' && <Img id={a.id} alt={a.name} />}
          {a.kind === 'video' && <div className="film">{a.frames!.map(f => <Img key={f.id} id={f.id} alt={a.name} />)}</div>}
          {a.kind === 'video' && <div className="acap mono">{a.name} · {a.frames!.length} frames</div>}
          {a.kind === 'text' && (
            <div className="tfile mono">
              <Icon name="file" size={14} />{a.name}
              <span>{Math.ceil((a.text?.length ?? 0) / 1000)}k chars</span>
            </div>
          )}
          {onRemove && (
            <button className="x" title="remove" onClick={() => onRemove(a.id)}>
              <Icon name="x" size={12} />
            </button>
          )}
        </div>
      ))}
    </div>
  )
}

function RunFileView({ f }: { f: RunFile }) {
  const url = useAsset(f.assetId)
  const [z, setZ] = useState(false)
  if (!url) return null
  if (f.mime.startsWith('image/')) {
    return (
      <figure className="fig">
        <img src={url} alt={f.name} className={z ? 'zoomed' : ''} onClick={() => setZ(v => !v)} />
        <figcaption className="mono"><span>{f.name}</span><a href={url} download={f.name}>save</a></figcaption>
      </figure>
    )
  }
  if (f.mime.startsWith('video/')) {
    return (
      <figure className="fig">
        <video src={url} controls loop muted playsInline />
        <figcaption className="mono"><span>{f.name}</span><a href={url} download={f.name}>save</a></figcaption>
      </figure>
    )
  }
  return <a className="filelink mono" href={url} download={f.name}><Icon name="file" size={13} />{f.name}</a>
}

export function RunOutput({ res, onSend }: { res: RunResult; onSend?: () => void }) {
  const status = res.running ? 'running…'
    : res.error ? 'could not run'
    : res.timedOut ? 'timed out'
    : res.ok ? `exit 0 · ${fmtDur(res.ms)}`
    : `exit ${res.exit} · ${fmtDur(res.ms)}`
  const empty = !res.running && !res.error && !res.stdout && !res.stderr && !res.files?.length
  return (
    <div className="runout">
      <div className="runhead mono">
        {res.running && <span className="eq"><i /><i /><i /></span>}
        <span>{status}</span>
        <span className="grow" />
        {onSend && !res.running && (
          <button className="tb" onClick={onSend}>send output to model ↵</button>
        )}
      </div>
      {res.error && <pre className="err">{res.error}</pre>}
      {res.stdout && <pre>{res.stdout}</pre>}
      {res.stderr && <pre className="err">{res.stderr}</pre>}
      {empty && <pre className="mute">(no output)</pre>}
      {!!res.files?.length && <div className="figs">{res.files.map(f => <RunFileView key={f.assetId} f={f} />)}</div>}
    </div>
  )
}
