import fs from 'node:fs'
import base from './vite.config.ts'
const TOKEN_FILE = '/data/govindu.srimaan/summer-project/agent/backend/.exec_token'
const readTok = () => { try { return fs.readFileSync(TOKEN_FILE, 'utf8').trim() } catch (e) { return '' } }
export default async (env) => {
  const b = typeof base === 'function' ? await base(env) : (base || {})
  const old = b.server && b.server.proxy && b.server.proxy['/api']
  const o = typeof old === 'string' ? { target: old, changeOrigin: true }
          : (old || { target: 'http://127.0.0.1:8003', changeOrigin: true })
  const prev = o.configure
  o.configure = (proxy, opts) => {
    if (prev) prev(proxy, opts)
    proxy.on('proxyReq', (req) => { const t = readTok(); if (t) req.setHeader('X-Flair-Token', t) })
  }
  b.server = Object.assign({}, b.server || {}, { proxy: Object.assign({}, (b.server && b.server.proxy) || {}, { '/api': o }) })
  return b
}
