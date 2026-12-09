import { useState } from 'react'
import { copyText } from './lib'

const P: Record<string, string> = {
  send: 'M12 19V5M5 12l7-7 7 7',
  stop: 'M7 7h10v10H7z',
  clip: 'M21 11.5l-8.5 8.5a5 5 0 01-7-7l9-9a3.5 3.5 0 015 5l-9 9a2 2 0 01-3-3l8-8',
  copy: 'M9 9h10v10H9zM5 15V5h10',
  check: 'M5 12l5 5 9-10',
  play: 'M7 5l12 7-12 7z',
  trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13',
  sun: 'M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M5 19l1.5-1.5M17.5 6.5L19 5',
  moon: 'M20 14.5A8 8 0 019.5 4a8 8 0 1010.5 10.5z',
  sliders: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 5v4M6 15v4',
  pulse: 'M3 12h4l2-6 4 12 2-6h6',
  panel: 'M4 5h16v14H4zM9 5v14',
  retry: 'M20 12a8 8 0 11-3-6.2M20 4v5h-5',
  x: 'M6 6l12 12M18 6L6 18',
  chev: 'M9 6l6 6-6 6',
  file: 'M6 3h8l4 4v14H6zM14 3v4h4',
  plus: 'M12 5v14M5 12h14',
  down: 'M12 5v14M6 13l6 6 6-6',
}
const FILLED = new Set(['play', 'stop'])

export function Icon({ name, size = 16 }: { name: string; size?: number }) {
  const d = P[name]
  if (!d) console.warn('Icon: unknown name', name)
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill={FILLED.has(name) ? 'currentColor' : 'none'}
      stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={d || 'M6 6h12v12H6z'} />
    </svg>
  )
}

export function CopyButton({ text, label }: { text: string; label?: string }) {
  const [ok, setOk] = useState(false)
  return (
    <button type="button" className="ib sm" title="copy"
      onClick={() => { if (copyText(text)) { setOk(true); setTimeout(() => setOk(false), 1200) } }}>
      <Icon name={ok ? 'check' : 'copy'} size={13} />{label && <span>{ok ? 'copied' : label}</span>}
    </button>
  )
}
