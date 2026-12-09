import { useEffect, useState } from 'react'
import type { RunFile, ToolRun } from './lib'
import { fmtDur } from './lib'
import { loadAsset } from './store'
import { openArtifact } from './Artifacts'

function Fig({ id, f }: { id: string; f: RunFile }) {
  const [src, setSrc] = useState('')
  useEffect(() => {
    let on = true
    Promise.resolve(loadAsset(f.assetId)).then((u: any) => { if (on) setSrc(u || '') }).catch(() => {})
    return () => { on = false }
  }, [f.assetId])
  if (!f.mime.startsWith('image/')) return <span className="tc-file mono">{f.name}</span>
  return src
    ? <img className="tc-img" src={src} alt={f.name} title="open in side panel"
        onClick={() => openArtifact({ id: `${id}:${f.name}`, kind: 'image', title: f.name, assetId: f.assetId, mime: f.mime })} />
    : <span className="tc-file mono">loading {f.name}…</span>
}

function Card({ t }: { t: ToolRun }) {
  const run = t.status === 'running'
  const badge = run ? 'running…' : t.timedOut ? 'timed out' : t.ok ? 'ok' : 'failed'
  return (
    <div className={'tc ' + (run ? 'run' : t.ok ? 'ok' : 'bad')}>
      <div className="tc-h mono"><span className="tc-n">{t.name}</span><span>{badge}</span>{t.ms != null && <span>{fmtDur(t.ms)}</span>}</div>
      {t.code ? (
        <details open={run}>
          <summary className="mono">code · {t.code.split('\n').length} lines</summary>
          <pre className="tc-pre mono">{t.code}</pre>
        </details>
      ) : null}
      {t.stdout ? <pre className="tc-out mono">{t.stdout}</pre> : null}
      {t.stderr ? <pre className="tc-err mono">{t.stderr}</pre> : null}
      {!!t.files?.length && <div className="tc-figs">{t.files.map(f => <Fig key={f.name} id={t.id} f={f} />)}</div>}
    </div>
  )
}

export function ToolCards({ tools }: { tools: ToolRun[] }) {
  return <div className="tc-list">{tools.map(t => <Card key={t.id} t={t} />)}</div>
}
