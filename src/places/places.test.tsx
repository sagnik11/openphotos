import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { renderApp } from '../test/renderApp'
import { mockServer, signedInRoutes } from '../test/server'
import type { Place } from './api'
import { GEONAMES } from './credit'
import { PersonalPlaceDialog, RenamePlaceDialog } from './PlaceDialogs'
import { PlaceInfo } from './PlaceInfo'

// The whole flows run in the browser (e2e/places.spec.ts). Here: what depends on an answer they do not give.

afterEach(() => vi.restoreAllMocks())

const goa = { id: '11', name: 'Goa', customName: null }
const palolem: Place = {
  id: '111',
  kind: 'city',
  name: 'Palolem',
  customName: 'The beach',
  countryCode: 'IN',
  region: goa,
  country: { id: '1', name: 'India', customName: null },
  lat: 15.01,
  lon: 74.0232,
  radiusM: null,
}
const inRouter = (ui: ReactElement) => render(<MemoryRouter>{ui}</MemoryRouter>)

describe('the place in the info panel', () => {
  it('links the user’s own places, smallest first, with the credit', () => {
    inRouter(<PlaceInfo place={palolem} personal={[{ id: 'p1', name: 'Home' }]} own />)
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['Home', 'The beach', 'Goa', 'India'])
    expect(screen.getByRole('link', { name: 'The beach' })).toHaveAttribute('href', '/places/111')
    expect(screen.getByRole('link', { name: GEONAMES.text })).toBeInTheDocument()
  })

  it('does not link a place of someone else’s photo, which is not on a page of the user’s', () => {
    inRouter(<PlaceInfo place={palolem} personal={[]} own={false} />)
    expect(screen.getByText('The beach')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'The beach' })).not.toBeInTheDocument()
  })

  it('is nothing without a place, or for a server that does not send one', () => {
    const { container } = inRouter(<PlaceInfo place={null} personal={undefined} own />)
    expect(container).toBeEmptyDOMElement()
  })
})

describe('the place dialogs', () => {
  it('typing the original name takes the own name away', async () => {
    const server = mockServer({ 'DELETE /api/places/111/name': { body: { ...palolem, customName: null } } })
    const onDone = vi.fn()
    render(<RenamePlaceDialog place={palolem} onDone={onDone} onClose={() => {}} />)
    const field = screen.getByLabelText('Your name for this place')
    expect(field).toHaveValue('The beach')
    await userEvent.clear(field)
    await userEvent.type(field, 'Palolem{Enter}')
    await waitFor(() => expect(onDone).toHaveBeenCalledWith(expect.objectContaining({ customName: null })))
    expect(server.find('DELETE', '/api/places/111/name')).toHaveLength(1)
  })

  it('says why a place could not be added, and stays open', async () => {
    mockServer({ 'POST /api/places/personal': { status: 409, body: { detail: { code: 'too_many_places', message: 'Too many.' } } } })
    const onClose = vi.fn()
    render(<PersonalPlaceDialog place={null} onDone={() => {}} onClose={onClose} />)
    await userEvent.type(screen.getByLabelText('Name'), 'Home')
    await userEvent.type(screen.getByLabelText('Latitude'), '15.01, 74.0232')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/^You have as many places/)).toBeInTheDocument()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('checks the radius', async () => {
    const server = mockServer({})
    render(<PersonalPlaceDialog place={{ ...palolem, kind: 'personal', customName: null, radiusM: 200 }} onDone={() => {}} onClose={() => {}} />)
    const radius = screen.getByLabelText('Radius in metres')
    await userEvent.clear(radius)
    await userEvent.type(radius, '10')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(within(screen.getByRole('alert')).getByRole('link')).toHaveTextContent('Enter a radius from 25 to 50,000 metres.')
    expect(server.calls).toHaveLength(0)
  })
})

describe('the Places page', () => {
  it('offers to try again when the list does not load', async () => {
    const routes = signedInRoutes()
    const server = mockServer({ ...routes, 'GET /api/places': { status: 500, body: { detail: { code: 'internal', message: 'x' } } } })
    renderApp('/places')
    expect(await screen.findByText('The places could not be loaded.', undefined, { timeout: 15_000 })).toBeInTheDocument()
    server.routes['GET /api/places'] = { body: { countries: [], personal: [], noLocation: 0, unnamed: 0, attribution: GEONAMES, syncToken: '0' } }
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText(/^Photos taken with location turned on/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /^No location/ })).toHaveAttribute('href', '/?loc=no')
  }, 30_000)

  it('does not exist in the browser-only library', async () => {
    renderApp('/places')
    expect(await screen.findByRole('heading', { name: /not found/i })).toBeInTheDocument()
  })
})
