import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

// The same policy is in index.html as a <meta> tag. The header adds frame-ancestors,
// which browsers ignore when it is delivered via <meta>.
const contentSecurityPolicy = [
  "default-src 'self'",
  "img-src 'self' data: blob:",
  "style-src 'self' 'unsafe-inline'",
  "font-src 'self' data:",
  "connect-src 'self'",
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

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), devSkipsCsp],
  preview: {
    headers: {
      'Content-Security-Policy': contentSecurityPolicy,
    },
  },
})
