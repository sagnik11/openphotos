/**
 * Cloudflare R2 as a storage preset: R2 speaks the S3 API, so the wizard sends an ordinary S3 connection
 * with the endpoint derived from the account ID. Region is `auto` (R2 has no regions in the S3 sense) and
 * addressing is path-style. The server picks the checksum mode R2 accepts from the endpoint's host name
 * (server/README.md, "Checksum note"), so the form does not send one.
 */

export type R2Jurisdiction = 'default' | 'eu'

export const R2_JURISDICTIONS: readonly R2Jurisdiction[] = ['default', 'eu']

/** A Cloudflare account ID: 32 hexadecimal characters (shown in the dashboard's R2 overview). */
const ACCOUNT_ID = /^[0-9a-f]{32}$/

/** Trims and lower-cases what was pasted, so a copied ID with spaces or capitals still works. */
export function normalizeAccountId(value: string): string {
  return value.trim().toLowerCase()
}

export function isR2AccountId(value: string): boolean {
  return ACCOUNT_ID.test(normalizeAccountId(value))
}

/** The S3 API endpoint of an account: https://<account_id>.r2.cloudflarestorage.com, or .eu. for the EU jurisdiction. */
export function r2Endpoint(accountId: string, jurisdiction: R2Jurisdiction): string {
  const id = normalizeAccountId(accountId)
  if (!ACCOUNT_ID.test(id)) throw new Error('invalid R2 account ID')
  return jurisdiction === 'eu' ? `https://${id}.eu.r2.cloudflarestorage.com` : `https://${id}.r2.cloudflarestorage.com`
}

/** Whether a saved endpoint is R2 (by host name, as the server decides it). */
export function isR2Endpoint(endpoint: string | null | undefined): boolean {
  if (!endpoint) return false
  try {
    const host = new URL(endpoint).hostname.toLowerCase().replace(/\.$/, '')
    return host.endsWith('.r2.cloudflarestorage.com')
  } catch {
    return false
  }
}

/** The settings the R2 option sends: an S3 connection with R2's endpoint, region `auto` and path-style addresses. */
export function r2Connection(accountId: string, jurisdiction: R2Jurisdiction) {
  return { endpoint: r2Endpoint(accountId, jurisdiction), region: 'auto', pathStyle: true } as const
}
