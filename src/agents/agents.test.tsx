import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { member, mockServer, owner, signedInRoutes } from '../test/server'
import { renderApp, where } from '../test/renderApp'
import type { Agents, Asking } from './api'
import { browser } from './browser'

const SITE = 'https://photos.example.test'
const REQUEST = 'response_type=code&client_id=https%3A%2F%2Fclaude.ai%2Fc&state=a%2Bb'
const SIGNED = `${REQUEST}&exp=1&sig=abc`
const CLAUDE: Asking = { name: 'Claude', site: 'claude.ai', known: true, sendsTo: 'claude.ai', permissions: ['photos.read', 'photos.organise'], stays: true }
const AGENTS: Agents = { available: true, on: true, url: `${SITE}/mcp`, permissions: ['photos.read'], connections: [] }

const go = vi.fn()
const replace = vi.fn()
beforeEach(() => {
  sessionStorage.clear()
  go.mockReset()
  replace.mockReset()
  browser.go = go
  browser.replace = replace
})

const server = (asking: Partial<Asking> = {}, agents: Partial<Agents> = {}, more: Parameters<typeof mockServer>[0] = {}) =>
  mockServer({
    ...signedInRoutes(),
    'POST /api/auth/connect/inspect': { body: { ...CLAUDE, ...asking } },
    'POST /api/auth/oauth2/consent': { body: { redirect: true, url: 'https://claude.ai/api/mcp/auth_callback?code=c&state=a%2Bb' } },
    'GET /api/agents': { body: { ...AGENTS, ...agents } },
    ...more,
  })

describe('the question', () => {
  it('asks for the sign-in first and keeps the whole request', async () => {
    mockServer({ ...signedInRoutes(), 'GET /api/auth/get-session': { body: null } })
    renderApp(`/connect?${REQUEST}`)
    await screen.findByRole('heading', { name: 'Sign in' })
    expect(new URLSearchParams(where().search).get('next')).toBe(`/connect?${REQUEST}`)
    expect(replace).not.toHaveBeenCalled()
  })

  it('goes back to the service with it once somebody is signed in, and not round for ever', async () => {
    server()
    const { unmount } = renderApp(`/connect?${REQUEST}`)
    await waitFor(() => expect(replace).toHaveBeenCalledWith(`/api/auth/oauth2/authorize?${REQUEST}`))
    unmount()
    renderApp(`/connect?${REQUEST}`)
    expect(await screen.findByRole('heading', { name: 'This app can’t be connected' })).toBeInTheDocument()
    expect(replace).toHaveBeenCalledTimes(1)
  })

  it('says who asks, what for, and where the photos go, and sends the answer with what was offered', async () => {
    const calls = server()
    renderApp(`/connect?${SIGNED}`)
    expect(await screen.findByRole('heading', { name: 'Connect Claude to your photos?' })).toBeInTheDocument()
    expect(screen.getByText('Photos and frames that Claude looks at are sent to Anthropic, the company behind Claude.')).toBeInTheDocument()
    expect(screen.getByText('Your answer goes to claude.ai.')).toBeInTheDocument()
    expect(screen.getByText(/owner@example.com/)).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    // Asked for, but there is nothing yet that it would open.
    expect(screen.queryByText('Organise.')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }))
    await waitFor(() => expect(go).toHaveBeenCalledWith('https://claude.ai/api/mcp/auth_callback?code=c&state=a%2Bb'))
    expect(calls.find('POST', '/api/auth/connect/inspect')[0]!.body).toEqual({ oauth_query: SIGNED })
    const [consent] = calls.find('POST', '/api/auth/oauth2/consent')
    expect(consent!.body).toEqual({ accept: true, scope: 'photos.read offline_access', oauth_query: SIGNED })
    expect(consent!.headers['x-openphotos-csrf']).toBe('1')
  })

  it('lets one choose, with changing things not ticked', async () => {
    const calls = server({}, { permissions: ['photos.read', 'photos.organise'] })
    renderApp(`/connect?${SIGNED}`)
    const look = await screen.findByRole('checkbox', { name: /^Look\./ })
    const organise = screen.getByRole('checkbox', { name: /^Organise\./ })
    expect(look).toBeChecked()
    expect(organise).not.toBeChecked()
    await userEvent.click(look)
    expect(screen.getByRole('button', { name: 'Connect' })).toBeDisabled()
    await userEvent.click(organise)
    await userEvent.click(screen.getByRole('button', { name: 'Connect' }))
    await waitFor(() => expect(go).toHaveBeenCalled())
    expect(calls.find('POST', '/api/auth/oauth2/consent')[0]!.body).toMatchObject({ scope: 'photos.organise offline_access' })
  })

  it('warns of an app it does not know, whatever that calls itself', async () => {
    server({ name: 'Claude <b>by Anthropic</b>', site: 'apps.example.com', known: false, sendsTo: null, stays: false })
    renderApp(`/connect?${SIGNED}`)
    const warning = await screen.findByRole('alert')
    expect(warning).toHaveTextContent('This server doesn’t know this app. It calls itself “Claude <b>by Anthropic</b>” and describes itself at apps.example.com.')
    expect(screen.getByText(/sent to whoever runs apps.example.com/)).toBeInTheDocument()
    expect(screen.queryByText(/the company behind Claude/)).not.toBeInTheDocument()
    expect(screen.getByText('Your answer goes to a program on this computer.')).toBeInTheDocument()
  })

  it('does not call a kind of address a site', async () => {
    server({ known: false, site: 'apps.example.com', sendsTo: 'evilapp:' })
    renderApp(`/connect?${SIGNED}`)
    expect(await screen.findByText('Your answer goes to whichever program on this device opens “evilapp:” addresses.')).toBeInTheDocument()
  })

  it('asks for the sign-in again after a long time, and comes back to the same question', async () => {
    const calls = server({}, {}, { 'POST /api/auth/oauth2/consent': { status: 403, body: { code: 'SESSION_NOT_FRESH', message: 'Sign in again to continue.' } } })
    renderApp(`/connect?${SIGNED}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Connect' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Sign in again' }))
    await screen.findByRole('heading', { name: 'Sign in' })
    expect(new URLSearchParams(where().search).get('next')).toBe(`/connect?${SIGNED}`)
    expect(calls.find('POST', '/api/auth/oauth2/consent')).toHaveLength(1)
    expect(go).not.toHaveBeenCalled()
  })

  it('tells the app when the answer is no', async () => {
    const calls = server({}, {}, { 'POST /api/auth/oauth2/consent': { body: { url: 'https://claude.ai/api/mcp/auth_callback?error=access_denied' } } })
    renderApp(`/connect?${SIGNED}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(go).toHaveBeenCalledWith(expect.stringContaining('access_denied')))
    expect(calls.find('POST', '/api/auth/oauth2/consent')[0]!.body).toEqual({ accept: false, oauth_query: SIGNED })
  })

  it('never runs an address as a script', async () => {
    server({}, {}, { 'POST /api/auth/oauth2/consent': { body: { url: 'javascript:alert(1)' } } })
    renderApp(`/connect?${SIGNED}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Connect' }))
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(go).not.toHaveBeenCalled()
  })

  it.each([
    ['error=off', 'switched off on this server'],
    ['error=busy', 'Too many tries'],
    ['error=invalid_client&error_description=Send+your+password+to+evil.example', 'description of the app'],
    ['error=whatever', 'Something is missing'],
    ['', 'Something is missing'],
  ])('says in its own words why not (%s)', async (query, words) => {
    const calls = server()
    renderApp(`/connect?${query}`)
    expect(await screen.findByRole('heading', { name: 'This app can’t be connected' })).toBeInTheDocument()
    expect(screen.getByText(new RegExp(words))).toBeInTheDocument()
    expect(document.body).not.toHaveTextContent('evil.example')
    expect(calls.find('POST', '/api/auth/connect/inspect')).toEqual([])
  })

  it('says when the request is over', async () => {
    server({}, {}, { 'POST /api/auth/connect/inspect': { status: 400, body: { error: 'invalid_signature' } } })
    renderApp(`/connect?${SIGNED}`)
    expect(await screen.findByText(/This request is over/)).toBeInTheDocument()
  })

  it('refuses an app that asks for nothing that is here', async () => {
    server({ permissions: ['photos.organise'] })
    renderApp(`/connect?${SIGNED}`)
    expect(await screen.findByText(/Something is missing/)).toBeInTheDocument()
  })
})

describe('the section on the Account page', () => {
  const connection = { id: 'c1', name: 'Claude', site: 'claude.ai', known: true, permissions: ['photos.read' as const], connectedAt: '2026-12-25T10:00:00Z', lastUsedAt: null }
  const section = async () => within(await screen.findByRole('region', { name: 'Connected apps' }))

  it('says how to connect, and ends a connection', async () => {
    const calls = server({}, { permissions: ['photos.read', 'photos.organise'], connections: [connection, { ...connection, id: 'c2', name: null, site: 'apps.example.com', known: false }] }, { 'DELETE /api/agents/connections/c1': { status: 204 } })
    renderApp('/account')
    const panel = await section()
    // Beside "Sign out all other devices", which does not end them.
    const sessions = screen.getByRole('region', { name: 'Where you are signed in' })
    expect(await within(sessions).findByText(/doesn’t disconnect apps such as Claude/)).toBeInTheDocument()
    const there = within(sessions).getByRole('link', { name: 'See your connected apps' }).getAttribute('href')!
    expect(document.querySelector(there)).toHaveTextContent('Connected apps')
    expect(panel.getByLabelText('Address of this server for Claude')).toHaveValue(`${SITE}/mcp`)
    expect(panel.getByText(`claude mcp add --transport http openphotos ${SITE}/mcp`)).toBeInTheDocument()
    expect(panel.getByText('Described at apps.example.com')).toBeInTheDocument()
    expect(panel.getByText('To change what an app may do, disconnect it and connect it again.')).toBeInTheDocument()
    await userEvent.click(panel.getByRole('button', { name: 'Disconnect Claude' }))
    expect(await panel.findByText('Claude is disconnected.')).toBeInTheDocument()
    expect(calls.find('DELETE', '/api/agents/connections/c1')).toHaveLength(1)
    expect(panel.queryByRole('button', { name: 'Disconnect Claude' })).not.toBeInTheDocument()
    expect(panel.getByRole('button', { name: 'Disconnect apps.example.com' })).toBeInTheDocument()
  })

  it('gives the owner the switch for everybody', async () => {
    const calls = server({}, {}, { 'PUT /api/agents/server': { body: { ...AGENTS, on: false } } })
    renderApp('/account')
    const panel = await section()
    const toggle = panel.getByRole('switch', { name: 'Connected apps on this server' })
    expect(toggle).toBeChecked()
    await userEvent.click(toggle)
    await waitFor(() => expect(toggle).not.toBeChecked())
    expect(calls.find('PUT', '/api/agents/server')[0]!.body).toEqual({ on: false })
    expect(panel.queryByLabelText('Address of this server for Claude')).not.toBeInTheDocument()
  })

  it('tells the others that it is off, and still lets them disconnect', async () => {
    mockServer({ ...signedInRoutes(member), 'GET /api/agents': { body: { ...AGENTS, on: false, connections: [connection] } } })
    renderApp('/account')
    const panel = await section()
    expect(panel.getByText(/The owner of this server has switched connected apps off/)).toBeInTheDocument()
    expect(panel.queryByRole('switch')).not.toBeInTheDocument()
    expect(panel.getByRole('button', { name: 'Disconnect Claude' })).toBeInTheDocument()
  })

  it.each([{ status: 404 }, { body: { ...AGENTS, available: false } }])('is not there when the server does not have it (%o)', async (reply) => {
    const calls = mockServer({ ...signedInRoutes(owner), 'GET /api/agents': reply })
    renderApp('/account')
    await screen.findByRole('heading', { name: 'Account' })
    await waitFor(() => expect(calls.find('GET', '/api/agents')).toHaveLength(1))
    expect(screen.queryByRole('region', { name: 'Connected apps' })).not.toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'See your connected apps' })).not.toBeInTheDocument()
  })
})
