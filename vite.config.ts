import { defineConfig, type Plugin, type ProxyOptions } from 'vite'
import react from '@vitejs/plugin-react'

// The same policy is in index.html as a <meta> tag. The header adds frame-ancestors,
// which browsers ignore when it is delivered via <meta>. The production proxy (deploy/Caddyfile)
// sends this exact header; scripts/check-csp.mjs (npm run check:csp) keeps the three in step.
const contentSecurityPolicy = [
  "default-src 'self'",
  "img-src 'self' data: blob:",
  "style-src 'self' 'unsafe-inline'",
  "font-src 'self' data:",
  "connect-src 'self'",
  "worker-src 'self'",
  "manifest-src 'self'",
  "object-src 'none'",
  "base-uri 'self'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join('; ')

// Dev is not covered by the policy: the React refresh preamble and Vite's HMR client need
// inline scripts and a websocket, which the policy forbids. The meta tag is removed in dev only.
const devSkipsCsp: Plugin = {
  name: 'openphotos-dev-skip-csp-meta',
  transformIndexHtml: {
    order: 'post',
    handler(html, ctx) {
      return ctx.server ? html.replace(/\s*<meta http-equiv="Content-Security-Policy"[^>]*>/, '') : html
    },
  },
}

// One origin, as in production (03-architecture.md section 12): /api/auth/* goes to the auth
// service, the rest of /api/* to FastAPI, everything else is the web client. The browser only
// ever talks to this origin, so connect-src 'self' in the policy above is unchanged. The
// production reverse proxy is deploy/Caddyfile. More specific prefixes must come first.
//
// The web client also runs without a server (photos stay in the browser). It needs a clear "there is no server" for
// that, a 404, because a 5xx is a server that is not up yet. When nothing listens on the default port there is none:
// say so for the path the client asks first. With OPENPHOTOS_API_URL set there is meant to be one, so its errors stay.
const sayNoServer: ProxyOptions['configure'] = (proxy) => {
  if (process.env.OPENPHOTOS_API_URL) return
  proxy.on('error', (error, req, res) => {
    const refused = (error as NodeJS.ErrnoException).code === 'ECONNREFUSED'
    if (refused && req.url === '/api/health' && 'writeHead' in res && !res.headersSent) res.writeHead(404).end()
  })
}

const apiProxy = {
  '/api/auth': { target: process.env.OPENPHOTOS_AUTH_URL ?? 'http://127.0.0.1:8081' },
  '/api': { target: process.env.OPENPHOTOS_API_URL ?? 'http://127.0.0.1:8080', configure: sayNoServer },
  // Connected apps (docs/design/connecting-agents.md).
  '^/(mcp(\\?|$)|\\.well-known/(oauth-|openid-configuration))': { target: process.env.OPENPHOTOS_API_URL ?? 'http://127.0.0.1:8080' },
}

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), devSkipsCsp],
  server: {
    proxy: apiProxy,
  },
  preview: {
    proxy: apiProxy,
    headers: {
      'Content-Security-Policy': contentSecurityPolicy,
    },
  },
})
