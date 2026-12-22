/**
 * Deep Zoom (DZI) tile geometry for the viewer (OP-039), as the server writes it (server/README.md, "Deep zoom"):
 * `tileSize` px tiles with `overlap` px on inner edges, level `L` of a `W x H` picture is
 * `ceil(W / 2^(max - L)) x ceil(H / 2^(max - L))` with `max = ceil(log2(max(W, H)))`, and only levels
 * `minLevel..maxLevel` exist. Pure functions; the loader and the stage draw with them.
 */
export type TileLevel = { level: number; width: number; height: number; columns: number; rows: number }

export type TileManifest = {
  width: number
  height: number
  tileSize: number
  overlap: number
  minLevel: number
  maxLevel: number
  levels: TileLevel[]
  /** `image`, `embedded` (a RAW's full-size camera JPEG) or `demosaic` (developed from the RAW). */
  source: string
  /** `/api/assets/<id>/tiles/{level}/{x}_{y}?v=<version>` */
  tileUrl: string
}

export type TileRef = { level: number; x: number; y: number }
export type Rect = { left: number; top: number; right: number; bottom: number }

const isInt = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 0

/** The level geometry computed from the picture size, for a manifest that does not list it. */
export function levelGeometry(width: number, height: number, tileSize: number, level: number, maxLevel: number): TileLevel {
  const f = 2 ** (maxLevel - level)
  const w = Math.max(1, Math.ceil(width / f))
  const h = Math.max(1, Math.ceil(height / f))
  return { level, width: w, height: h, columns: Math.ceil(w / tileSize), rows: Math.ceil(h / tileSize) }
}

/** Checks the server's answer; null when it is not a usable manifest (the viewer then stays on the preview). */
export function parseManifest(data: unknown): TileManifest | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  const { width, height, tileSize, overlap, minLevel, maxLevel, tileUrl } = d
  if (!isInt(width) || !isInt(height) || !isInt(tileSize) || !isInt(overlap) || !isInt(minLevel) || !isInt(maxLevel)) return null
  if (width === 0 || height === 0 || tileSize === 0 || minLevel > maxLevel || maxLevel > 30) return null
  if (typeof tileUrl !== 'string' || !tileUrl.startsWith('/') || !tileUrl.includes('{level}')) return null
  const listed = Array.isArray(d.levels) ? (d.levels as TileLevel[]) : []
  const levels: TileLevel[] = []
  for (let level = minLevel; level <= maxLevel; level++) {
    const given = listed.find((l) => l && l.level === level)
    levels.push(
      given && isInt(given.width) && isInt(given.height) && isInt(given.columns) && isInt(given.rows)
        ? { level, width: given.width, height: given.height, columns: given.columns, rows: given.rows }
        : levelGeometry(width, height, tileSize, level, maxLevel),
    )
  }
  return { width, height, tileSize, overlap, minLevel, maxLevel, levels, source: typeof d.source === 'string' ? d.source : 'image', tileUrl }
}

export const tileKey = (t: TileRef) => `${t.level}/${t.x}_${t.y}`

export const tileUrlOf = (m: TileManifest, t: TileRef) =>
  m.tileUrl.replace('{level}', String(t.level)).replace('{x}', String(t.x)).replace('{y}', String(t.y))

export const levelOf = (m: TileManifest, level: number): TileLevel => m.levels[level - m.minLevel]!

/**
 * The level to draw when the picture is `deviceWidth` device pixels wide on screen: the smallest whose width covers
 * it (each screen pixel gets at least one tile pixel), or full size when zoomed past 100 %.
 */
export function levelFor(m: TileManifest, deviceWidth: number): TileLevel {
  for (const l of m.levels) if (l.width >= deviceWidth) return l
  return m.levels[m.levels.length - 1]!
}

/** What tile `(x, y)` covers in its level's pixels, overlap included (its image is exactly this size). */
export function tileBounds(m: TileManifest, l: TileLevel, x: number, y: number): Rect {
  const s = m.tileSize
  const o = m.overlap
  return {
    left: x * s - (x > 0 ? o : 0),
    top: y * s - (y > 0 ? o : 0),
    right: Math.min((x + 1) * s + o, l.width),
    bottom: Math.min((y + 1) * s + o, l.height),
  }
}

/** The tiles of level `l` that overlap `rect` (level pixels), nearest the centre first so the middle loads first. */
export function tilesIn(m: TileManifest, l: TileLevel, rect: Rect): TileRef[] {
  const s = m.tileSize
  if (rect.right <= rect.left || rect.bottom <= rect.top) return []
  const c0 = Math.max(0, Math.floor(rect.left / s))
  const c1 = Math.min(l.columns - 1, Math.floor((rect.right - 1e-6) / s))
  const r0 = Math.max(0, Math.floor(rect.top / s))
  const r1 = Math.min(l.rows - 1, Math.floor((rect.bottom - 1e-6) / s))
  const cx = (rect.left + rect.right) / 2 / s - 0.5
  const cy = (rect.top + rect.bottom) / 2 / s - 0.5
  const out: TileRef[] = []
  for (let y = r0; y <= r1; y++) for (let x = c0; x <= c1; x++) out.push({ level: l.level, x, y })
  return out.sort((a, b) => (a.x - cx) ** 2 + (a.y - cy) ** 2 - ((b.x - cx) ** 2 + (b.y - cy) ** 2))
}
