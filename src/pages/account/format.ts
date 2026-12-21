export const formatDate = (iso: string | Date | null | undefined, locale?: string) =>
  iso ? new Date(iso).toLocaleString(locale, { dateStyle: 'medium', timeStyle: 'short' }) : ''

/** A short description of a browser from its user agent (no library: a few well-known tokens). */
export function describeAgent(agent: string | null | undefined, fallback: string): string {
  if (!agent) return fallback
  const browser = /Edg\//.test(agent) ? 'Edge' : /Firefox\//.test(agent) ? 'Firefox' : /Chrome\//.test(agent) ? 'Chrome' : /Safari\//.test(agent) ? 'Safari' : null
  const os = /Windows/.test(agent) ? 'Windows' : /iPhone|iPad/.test(agent) ? 'iOS' : /Android/.test(agent) ? 'Android' : /Mac OS X/.test(agent) ? 'macOS' : /Linux/.test(agent) ? 'Linux' : null
  return [browser, os].filter(Boolean).join(' · ') || fallback
}
