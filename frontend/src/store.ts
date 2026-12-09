import { useEffect, useState } from 'react'

const mem = new Map<string, string>()
let dbp: Promise<IDBDatabase> | null = null
const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2)

function db(): Promise<IDBDatabase> {
  if (!dbp) {
    dbp = new Promise((res, rej) => {
      const r = indexedDB.open('flair2', 1)
      r.onupgradeneeded = () => r.result.createObjectStore('assets')
      r.onsuccess = () => res(r.result)
      r.onerror = () => rej(r.error)
    })
  }
  return dbp
}

export async function saveAsset(dataUrl: string, id: string = uid()): Promise<string> {
  mem.set(id, dataUrl)
  try {
    const d = await db()
    await new Promise<void>((res, rej) => {
      const tx = d.transaction('assets', 'readwrite')
      tx.objectStore('assets').put(dataUrl, id)
      tx.oncomplete = () => res()
      tx.onerror = () => rej(tx.error)
    })
  } catch { /* the in-memory copy still works for this session */ }
  return id
}

export async function loadAsset(id: string): Promise<string | undefined> {
  if (mem.has(id)) return mem.get(id)
  try {
    const d = await db()
    const v = await new Promise<string | undefined>((res, rej) => {
      const r = d.transaction('assets').objectStore('assets').get(id)
      r.onsuccess = () => res(r.result)
      r.onerror = () => rej(r.error)
    })
    if (v) mem.set(id, v)
    return v
  } catch { return undefined }
}

export function useAsset(id?: string) {
  const [url, setUrl] = useState<string | undefined>(id ? mem.get(id) : undefined)
  useEffect(() => {
    let on = true
    if (!id) { setUrl(undefined); return }
    loadAsset(id).then(u => { if (on) setUrl(u) })
    return () => { on = false }
  }, [id])
  return url
}
