import { describe, expect, it } from 'vitest'
import { isR2AccountId, isR2Endpoint, normalizeAccountId, r2Connection, r2Endpoint } from './r2'

const ID = '0123456789abcdef0123456789abcdef'

describe('Cloudflare R2 preset', () => {
  it('accepts 32 hexadecimal characters as an account ID, pasted with spaces or capitals', () => {
    expect(isR2AccountId(ID)).toBe(true)
    expect(isR2AccountId(`  ${ID.toUpperCase()} `)).toBe(true)
    expect(normalizeAccountId(`  ${ID.toUpperCase()} `)).toBe(ID)
  })

  it.each([
    ['too short', ID.slice(1)],
    ['too long', `${ID}0`],
    ['not hex', `${ID.slice(1)}g`],
    ['a host name', `${ID}.r2.cloudflarestorage.com`],
    ['a URL', `https://${ID}.r2.cloudflarestorage.com`],
    ['empty', ''],
  ])('refuses an account ID that is %s', (_, value) => {
    expect(isR2AccountId(value)).toBe(false)
    expect(() => r2Endpoint(value, 'default')).toThrow()
  })

  it('derives the endpoint, with the EU jurisdiction as an option', () => {
    expect(r2Endpoint(ID, 'default')).toBe(`https://${ID}.r2.cloudflarestorage.com`)
    expect(r2Endpoint(ID.toUpperCase(), 'eu')).toBe(`https://${ID}.eu.r2.cloudflarestorage.com`)
  })

  it('sends region auto and path-style addresses', () => {
    expect(r2Connection(ID, 'eu')).toEqual({ endpoint: `https://${ID}.eu.r2.cloudflarestorage.com`, region: 'auto', pathStyle: true })
  })

  it('recognises R2 endpoints by host name only', () => {
    expect(isR2Endpoint(`https://${ID}.r2.cloudflarestorage.com`)).toBe(true)
    expect(isR2Endpoint(`https://${ID}.eu.r2.cloudflarestorage.com/`)).toBe(true)
    expect(isR2Endpoint(`https://${ID}.r2.cloudflarestorage.com.evil.example`)).toBe(false)
    expect(isR2Endpoint(`https://evil.example/${ID}.r2.cloudflarestorage.com`)).toBe(false)
    expect(isR2Endpoint('http://seaweedfs:8333')).toBe(false)
    expect(isR2Endpoint(null)).toBe(false)
    expect(isR2Endpoint('not a url')).toBe(false)
  })
})
