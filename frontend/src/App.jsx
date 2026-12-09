import { useCallback, useEffect, useState } from 'react'
import { ChatComposer } from './ChatComposer'
import { Thread } from './Thread'
import { useChats } from './useChats'
import { fmtDur, loadSettings, normSettings, relTime, saveSettings } from './lib'
import { Icon } from './Icons'

const MODELS = [
  { id: 'qwen4', label: 'Qwen4' },
  { id: 'qwen27b', label: 'Qwen 27B' },
]

function usePoll(url, ms) {
  const [data, setData] = useState(null)
  const [err, setErr] = useState(false)
  useEffect(() => {
    let on = true
    const go = async () => {
      try {
        const r = await fetch(url, { cache: 'no-store' })
        if (!r.ok) throw new Error(String(r.status))
        const j = await r.json()
        if (on) { setData(j); setErr(false) }
      } catch { if (on) setErr(true) }
    }
    go()
    const id = setInterval(go, ms)
    return () => { on = false; clearInterval(id) }
  }, [url, ms])
  return { data, err }
}

function Switch({ on, onClick, children }) {
  return (
    <button className={'toggle' + (on ? ' on' : '')} onClick={onClick} type="button">
      <span className="track"><i /></span>{children}
    </button>
  )
}

function SettingsSheet({ settings, setSettings, onClose, onClear }) {
  const set = k => e => setSettings(s => ({
    ...s, [k]: (e.target.type === 'number' || e.target.type === 'range') ? Number(e.target.value) : e.target.value,
  }))
  return (
    <div className="modal" onClick={onClose}>
      <div className="sheet" onClick={e => e.stopPropagation()}>
        <div className="sheet-h">
          settings<span className="grow" />
          <button className="iconbtn" onClick={onClose}><Icon name="x" /></button>
        </div>
        <div className="sheet-b">
          <div className="field">
            <label>auto-run</label>
            <div>
              <Switch on={settings.autoRun} onClick={() => setSettings(s => ({ ...s, autoRun: !s.autoRun }))}>enabled</Switch>
              <div className="sub">Runs the last Python block, then feeds stdout and any figures back to the model. Up to 3 rounds. Executes code on this server.</div>
            </div>
          </div>
          <div className="field">
            <label>temperature</label>
            <div>
              <input type="range" min="0" max="2" step="0.05" value={settings.temperature} onChange={set('temperature')} />
              <div className="sub">{Number(settings.temperature).toFixed(2)}</div>
            </div>
          </div>
          <div className="field">
            <label>max tokens</label>
            <div><input type="number" min="256" max="32768" step="256" value={settings.maxTokens} onChange={set('maxTokens')} /></div>
          </div>
          <div className="field">
            <label>system</label>
            <div><textarea value={settings.system} onChange={set('system')} spellCheck={false} /></div>
          </div>
          <div className="field">
            <label>image side</label>
            <div>
              <input type="number" min="256" max="2048" step="64" value={settings.imgSide} onChange={set('imgSide')} />
              <div className="sub">long edge, px. Images are downscaled in the browser before upload.</div>
            </div>
          </div>
          <div className="field">
            <label>video</label>
            <div>
              frames <input type="number" min="2" max="24" value={settings.frames} onChange={set('frames')} style={{ width: 70 }} />
              {' '}side <input type="number" min="256" max="1536" step="64" value={settings.frameSide} onChange={set('frameSide')} style={{ width: 90 }} />
              <div className="sub">Video is sampled into stills in the browser. Each frame is an image the model sees; keep frames × context small.</div>
            </div>
          </div>
          <div className="field">
            <label>exec token</label>
            <div>
              <input type="text" value={settings.token} onChange={set('token')} spellCheck={false} placeholder="contents of agent/backend/.exec_token" />
              <div className="sub">Optional: the dev server injects it. Only needed if you bypass :5174. Get it with: cat /data/govindu.srimaan/summer-project/agent/backend/.exec_token</div>
            </div>
          </div>
          <div className="field">
            <label>danger</label>
            <div>
              <button className="tb" onClick={onClear}><Icon name="trash" size={12} /> clear all conversations</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

function Inspector({ runId, onClose }) {
  const [events, setEvents] = useState(null)
  const [err, setErr] = useState('')
  useEffect(() => {
    let on = true
    fetch(`/api/runs/${runId}`)
      .then(r => (r.ok ? r.json() : r.text().then(t => Promise.reject(t.slice(0, 200)))))
      .then(j => { if (on) setEvents(j.events || []) })
      .catch(e => { if (on) setErr(String(e)) })
    return () => { on = false }
  }, [runId])
  const t0 = events?.[0]?.ts
  return (
    <div className="modal" onClick={onClose}>
      <div className="sheet" onClick={e => e.stopPropagation()}>
        <div className="sheet-h">
          run <span style={{ textTransform: 'none', letterSpacing: 0 }}>{runId}</span><span className="grow" />
          <button className="iconbtn" onClick={onClose}><Icon name="x" /></button>
        </div>
        <div className="sheet-b">
          {err && <div className="errbox mono">{err}</div>}
          {!events && !err && <div className="mono">loading events…</div>}
          {events?.length === 0 && <div className="mono">no events recorded for this run</div>}
          {events?.map((ev, i) => (
            <div className="evrow" key={ev.event_id || i}>
              <span>{ev.seq}</span>
              <span className={ev.event_type.includes('fail') ? 'bad' : ev.event_type.includes('cancel') ? 'warn' : ''}>{ev.event_type}</span>
              <div>
                <span className="mono">+{fmtDur((ev.ts - (t0 ?? ev.ts)) * 1000)}</span>
                <pre>{JSON.stringify(ev.data).slice(0, 400)}</pre>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}

export default function App() {
  const [settings, setSettings] = useState(loadSettings)
  const [draft, setDraft] = useState('')
  const [caps, setCaps] = useState(null)
  const [sheet, setSheet] = useState(null)
  const [inspect, setInspect] = useState(null)
  const [sideOpen, setSideOpen] = useState(false)

  useEffect(() => {
    saveSettings(settings)
    document.documentElement.dataset.theme = settings.theme
  }, [settings])

  useEffect(() => {
    fetch('/api/capabilities').then(r => (r.ok ? r.json() : null)).then(setCaps).catch(() => {})
  }, [])

  const modelsPoll = usePoll('/api/models', 6000)
  const sysPoll = usePoll('/api/system', 5000)
  const models = modelsPoll.data?.models
  const gpus = sysPoll.data?.gpus

  const chats = useChats(normSettings(settings), caps)

  const pick = useCallback((t) => {
    setDraft(t)
    setSideOpen(false)
    setTimeout(() => document.querySelector('textarea.ta')?.focus(), 0)
  }, [])

  useEffect(() => {
    const onKey = (e) => {
      /* Ctrl/Cmd+K is handled by the palette */
      if (e.key === 'Escape') { setSheet(null); setInspect(null); setSideOpen(false) }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const cur = models?.find(m => m.id === settings.model)
  const offline = !!models && cur?.online === false

  return (
    <div className="app">
      <aside className={'side' + (sideOpen ? ' open' : '')}>
        <div className="side-head">
          <div className="brand">Flair<span>2</span></div>
          <span className="grow" />
          <button className="iconbtn" title="new conversation" onClick={() => { chats.newChat(); setDraft('') }}>
            <Icon name="plus" />
          </button>
        </div>
        <div className="convs">
          {chats.convs.map(c => (
            <div key={c.id} className={'conv' + (c.id === chats.activeId ? ' on' : '')}
              onClick={() => { chats.select(c.id); setSideOpen(false) }}>
              <span className="ctitle">{c.title}</span>
              <span className="cmeta mono">{relTime(c.updatedAt)}</span>
              <button className="x" title="delete" onClick={e => { e.stopPropagation(); chats.deleteConv(c.id) }}>
                <Icon name="trash" size={12} />
              </button>
            </div>
          ))}
          {!chats.convs.length && <div className="empty mono">no conversations yet</div>}
        </div>
        <div className="side-foot mono">{chats.convs.length} conversations · local</div>
      </aside>

      <main className="main">
        <header className="top">
          <button className="iconbtn only-mobile" onClick={() => setSideOpen(v => !v)}><Icon name="panel" /></button>
          <div className="models">
            {MODELS.map(m => {
              const st = models?.find(x => x.id === m.id)
              const on = st ? st.online : null
              return (
                <button key={m.id} className={'mbtn' + (settings.model === m.id ? ' on' : '')}
                  title={st ? `${st.label}${st.latency_ms != null ? ' · ' + st.latency_ms + 'ms' : ''}` : m.label}
                  onClick={() => setSettings(s => ({ ...s, model: m.id }))}>
                  <span className={'dot ' + (on === null ? 'wait' : on ? 'on' : 'off')} />
                  <span className="mlabel">{st?.label || m.label}</span>
                  {st?.latency_ms != null && <span className="mlat">{st.latency_ms}ms</span>}
                </button>
              )
            })}
          </div>
          <span className="grow" />
          {!!gpus && (
            <div className="gpus">
              {gpus.map(g => (
                <div className="gpu" key={g.index}
                  title={`${g.name} · ${g.mem_used_mb}/${g.mem_total_mb} MiB · util ${g.util_pct}% · ${g.temp_c}°C`}>
                  <span className="mono">gpu{g.index}</span>
                  <span className="bar"><i style={{ width: (100 * g.mem_used_mb / g.mem_total_mb) + '%' }} /></span>
                  <span className="mono">{(g.mem_used_mb / 1024).toFixed(1)}G</span>
                  <span className={'mono util' + (g.util_pct > 90 ? ' hot' : '')}>{g.util_pct}%</span>
                </div>
              ))}
            </div>
          )}
          <Switch on={settings.thinking} onClick={() => setSettings(s => ({ ...s, thinking: !s.thinking }))}>think</Switch>
          <button className="iconbtn" title="settings" onClick={() => setSheet('settings')}><Icon name="sliders" /></button>
          <button className="iconbtn" title="theme" onClick={() => setSettings(s => ({ ...s, theme: s.theme === 'dark' ? 'light' : 'dark' }))}>
            <Icon name={settings.theme === 'dark' ? 'sun' : 'moon'} />
          </button>
        </header>

        {offline && <div className="banner warn"><Icon name="x" size={13} />{cur.label} is offline — start it or switch model. Sends will fail.</div>}
        {modelsPoll.err && <div className="banner bad"><Icon name="x" size={13} />backend unreachable on :8003 — is uvicorn running?</div>}

        <Thread conv={chats.active} caps={caps} onPick={pick}
          run={{ exec: chats.runCode, send: chats.sendOutput, busy: chats.busy }}
          onRegenerate={chats.regenerate} onInspect={setInspect} />

        <ChatComposer draft={draft} setDraft={setDraft} busy={chats.busy} live={chats.live}
          onSend={chats.send} onStop={chats.stop} settings={settings}
          visionOff={caps?.vision?.[settings.model] === false} />
      </main>

      {sheet === 'settings' && (
        <SettingsSheet settings={settings} setSettings={setSettings} onClose={() => setSheet(null)}
          onClear={() => { chats.convs.forEach(c => chats.deleteConv(c.id)); setSheet(null) }} />
      )}
      {inspect && <Inspector runId={inspect} onClose={() => setInspect(null)} />}
    </div>
  )
}
