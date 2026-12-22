import { describe, expect, it } from 'vitest'
import type { PlaceFacetData } from '../filters/facets'
import { idsWithin, namesById, pathTo, placeTree, searchTree, togglePlace } from './tree'

const place = (id: string, name: string, count: number, customName: string | null = null) => ({ id, name, customName, count })

const data: PlaceFacetData = {
  countries: [
    {
      ...place('1', 'India', 9),
      countryCode: 'IN',
      regions: [{ ...place('11', 'Goa', 5), cities: [place('111', 'Palolem', 3, 'The beach'), place('112', 'Panaji', 2)] }],
      cities: [place('119', 'Leh', 4)],
    },
    { ...place('2', 'Monaco', 1), countryCode: 'MC', regions: [], cities: [] },
  ],
  personal: [{ id: 'p', name: 'Home', count: 2 }],
  none: 3,
  unnamed: 0,
}
const tree = placeTree(data)

describe('the place tree', () => {
  it('has regions and the cities in no region side by side, most photos first', () => {
    expect(tree.map((n) => n.name)).toEqual(['India', 'Monaco'])
    expect(tree[0]!.children.map((n) => n.name)).toEqual(['Goa', 'Leh'])
    expect(idsWithin(tree[0]!)).toEqual(['11', '111', '112', '119'])
    expect(pathTo(tree, '111').map((n) => n.id)).toEqual(['1', '11', '111'])
    expect(pathTo(tree, 'x')).toEqual([])
  })

  it('names every place by id, with the name the user gave it', () => {
    expect(Object.fromEntries(namesById(data))).toMatchObject({ '1': 'India', '111': 'The beach', '119': 'Leh', p: 'Home' })
    expect(namesById(undefined).size).toBe(0)
  })

  it('finds places under what contains them; a match keeps what is in it', () => {
    const { nodes, open } = searchTree(tree, 'palo')
    expect(nodes.map((n) => n.id)).toEqual(['1'])
    expect(nodes[0]!.children.map((n) => n.id)).toEqual(['11'])
    expect(nodes[0]!.children[0]!.children.map((n) => n.id)).toEqual(['111'])
    expect([...open].sort()).toEqual(['1', '11'])
    expect(searchTree(tree, 'goa').nodes[0]!.children[0]!.children).toHaveLength(2)
    expect(searchTree(tree, 'zzz').nodes).toEqual([])
  })

  it('a choice never holds a place together with something in it', () => {
    expect(togglePlace(['111', '2', 'none'], '1', tree)).toEqual(['2', 'none', '1'])
    expect(togglePlace(['1', '2'], '111', tree)).toEqual(['2', '111'])
    expect(togglePlace(['111'], '112', tree)).toEqual(['111', '112'])
    expect(togglePlace(['111', '112'], '111', tree)).toEqual(['112'])
    expect(togglePlace(['1'], 'unlisted', tree)).toEqual(['1', 'unlisted'])
  })
})
