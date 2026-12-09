import { loadAsset, saveAsset } from './store'
import type { Attachment } from './lib'

const TEXT_EXT = /\.(txt|md|csv|tsv|json|py|js|ts|tsx|jsx|html|css|c|cpp|h|java|rs|go|sh|yaml|yml|toml|log|sql|xml)$/i

function loadImg(src: string): Promise<HTMLImageElement> {
  return new Promise((res, rej) => {
    const i = new Image()
    i.onload = () => res(i)
    i.onerror = () => rej(new Error('cannot decode image'))
    i.src = src
  })
}

function draw(src: CanvasImageSource, w: number, h: number, side: number, q = 0.85) {
  const k = Math.min(1, side / Math.max(w, h))
  const cw = Math.max(1, Math.round(w * k))
  const ch = Math.max(1, Math.round(h * k))
  const c = document.createElement('canvas')
  c.width = cw
  c.height = ch
  const ctx = c.getContext('2d')!
  ctx.fillStyle = '#fff'
  ctx.fillRect(0, 0, cw, ch)
  ctx.drawImage(src, 0, 0, cw, ch)
  return { url: c.toDataURL('image/jpeg', q), w: cw, h: ch }
}

export async function shrinkAsset(id: string, side: number): Promise<string> {
  const url = await loadAsset(id)
  if (!url) return id
  const img = await loadImg(url)
  return saveAsset(draw(img, img.naturalWidth, img.naturalHeight, side).url)
}

async function imageAttachment(file: File, side: number): Promise<Attachment> {
  const obj = URL.createObjectURL(file)
  try {
    const img = await loadImg(obj)
    const d = draw(img, img.naturalWidth, img.naturalHeight, side)
    return { id: await saveAsset(d.url), kind: 'image', name: file.name || 'image', mime: 'image/jpeg', w: d.w, h: d.h }
  } finally {
    URL.revokeObjectURL(obj)
  }
}

async function videoAttachment(file: File, n: number, side: number, progress: (s: string) => void): Promise<Attachment> {
  const url = URL.createObjectURL(file)
  const v = document.createElement('video')
  v.muted = true
  v.playsInline = true
  v.preload = 'auto'
  v.src = url
  try {
    await new Promise<void>((res, rej) => {
      v.onloadedmetadata = () => res()
      v.onerror = () => rej(new Error('cannot decode video (codec not supported by this browser)'))
    })
    const dur = isFinite(v.duration) && v.duration > 0 ? v.duration : 1
    const frames: { id: string; t: number }[] = []
    for (let i = 0; i < n; i++) {
      const t = Math.max(0, Math.min(dur - 0.05, ((i + 0.5) / n) * dur))
      await new Promise<void>(res => {
        v.onseeked = () => res()
        setTimeout(res, 3000)
        v.currentTime = t
      })
      const d = draw(v, v.videoWidth, v.videoHeight, side, 0.8)
      frames.push({ id: await saveAsset(d.url), t })
      progress(`frame ${i + 1}/${n}`)
    }
    return {
      id: frames[0].id, kind: 'video', name: file.name, mime: file.type || 'video/mp4',
      w: v.videoWidth, h: v.videoHeight, frames,
    }
  } finally {
    URL.revokeObjectURL(url)
  }
}

export async function toAttachments(
  files: File[],
  o: { imgSide: number; frames: number; frameSide: number },
  progress: (s: string) => void,
): Promise<Attachment[]> {
  const out: Attachment[] = []
  for (const f of files) {
    try {
      if (f.type.startsWith('image/')) {
        progress(`reading ${f.name}`)
        out.push(await imageAttachment(f, o.imgSide))
      } else if (f.type.startsWith('video/')) {
        out.push(await videoAttachment(f, o.frames, o.frameSide, s => progress(`${f.name}: ${s}`)))
      } else if (f.type.startsWith('text/') || f.type === 'application/json' || TEXT_EXT.test(f.name)) {
        const t = await f.text()
        out.push({ id: Math.random().toString(36).slice(2), kind: 'text', name: f.name, mime: f.type || 'text/plain', text: t.slice(0, 100_000) })
      } else {
        progress(`unsupported file type: ${f.name}`)
      }
    } catch (e: any) {
      progress(`${f.name}: ${e.message || e}`)
    }
  }
  return out
}
