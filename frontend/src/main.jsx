import { StrictMode, Component } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.jsx'

function bar(msg) {
  let b = document.getElementById('flair-err')
  if (!b) {
    b = document.createElement('div')
    b.id = 'flair-err'
    b.style.cssText = 'position:fixed;left:0;right:0;top:0;z-index:99999;background:#a02424;color:#fff;font:12px ui-monospace,monospace;padding:7px 12px;white-space:pre-wrap;cursor:pointer'
    b.title = 'click to dismiss'
    b.onclick = () => b.remove()
    document.body.appendChild(b)
  }
  b.textContent = msg
}
window.addEventListener('error', e => bar('JS error: ' + (e.message || e.error)))
window.addEventListener('unhandledrejection', e => bar('Unhandled: ' + (e.reason && e.reason.message || e.reason)))

function wipe() {
  Object.keys(localStorage).filter(k => k.startsWith('flair2.')).forEach(k => localStorage.removeItem(k))
  location.reload()
}

class Boundary extends Component {
  constructor(p) { super(p); this.state = { err: null } }
  static getDerivedStateFromError(err) { return { err } }
  render() {
    if (!this.state.err) return this.props.children
    return (
      <div style={{ padding: 24, font: '13px ui-monospace,monospace', color: '#a02424' }}>
        <h3>The interface crashed</h3>
        <pre style={{ whiteSpace: 'pre-wrap' }}>{String((this.state.err && this.state.err.stack) || this.state.err)}</pre>
        <button onClick={wipe} style={{ padding: '6px 10px', border: '1px solid #a02424', cursor: 'pointer' }}>clear local data and reload</button>
      </div>
    )
  }
}

createRoot(document.getElementById('root')).render(
  <StrictMode><Boundary><App /></Boundary></StrictMode>,
)
