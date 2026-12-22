/**
 * The Place facet's tree (OP-046): country, region, city, from the counts of `POST /api/facets`. A chosen country or
 * region takes everything in it, so a choice never holds a place together with something it contains.
 * Framework-free, unit-tested in tree.test.ts.
 */
import type { PlaceCount, PlaceFacetData } from '../filters/facets'
import { answersTo, placeName } from './names'

export type TreeNode = PlaceCount & { children: TreeNode[] }

/** Countries with their regions and the cities in no region, most photos first on every level. */
export function placeTree(data: PlaceFacetData): TreeNode[] {
  const node = ({ id, name, customName, count }: PlaceCount, children: TreeNode[] = []): TreeNode => ({ id, name, customName, count, children })
  const leaves = (places: PlaceCount[]) => places.map((p) => node(p))
  return data.countries.map((country) =>
    node(
      country,
      [...country.regions.map((region) => node(region, leaves(region.cities))), ...leaves(country.cities)].sort((a, b) => b.count - a.count),
    ),
  )
}

/** What each listed place is called, by id, for the chips. */
export function namesById(data: PlaceFacetData | undefined): Map<string, string> {
  const names = new Map<string, string>()
  const walk = (nodes: TreeNode[]) => {
    for (const node of nodes) {
      names.set(node.id, placeName(node))
      walk(node.children)
    }
  }
  if (data) {
    walk(placeTree(data))
    for (const p of data.personal) names.set(p.id, p.name)
  }
  return names
}

/**
 * The places that answer to a search text, under what contains them. `open` holds the ids to expand: those with a
 * match further down. A place that matches keeps everything in it.
 */
export function searchTree(nodes: readonly TreeNode[], text: string): { nodes: TreeNode[]; open: Set<string> } {
  const open = new Set<string>()
  const visit = (node: TreeNode): TreeNode | null => {
    const below = node.children.map(visit).filter((n) => n !== null)
    if (below.length > 0) open.add(node.id)
    if (answersTo(node, text)) return node
    return below.length > 0 ? { ...node, children: below } : null
  }
  return { nodes: nodes.map(visit).filter((n) => n !== null), open }
}

/** The ids of everything in a node, itself left out. */
export const idsWithin = (node: TreeNode): string[] => node.children.flatMap((c) => [c.id, ...idsWithin(c)])

/** From the country down to a place, itself included; empty when it is not in the tree. */
export function pathTo(nodes: readonly TreeNode[], id: string): TreeNode[] {
  for (const node of nodes) {
    if (node.id === id) return [node]
    const below = pathTo(node.children, id)
    if (below.length > 0) return [node, ...below]
  }
  return []
}

/**
 * Chooses a place or takes it back. Choosing one replaces what it contains (they add nothing), and also what contains
 * it: picking Goa while India is chosen narrows India down to Goa.
 */
export function togglePlace(selected: readonly string[], id: string, nodes: readonly TreeNode[]): string[] {
  if (selected.includes(id)) return selected.filter((s) => s !== id)
  const path = pathTo(nodes, id)
  const node = path.at(-1)
  const redundant = new Set(node ? [...path.map((n) => n.id), ...idsWithin(node)] : [])
  return [...selected.filter((s) => !redundant.has(s)), id]
}
