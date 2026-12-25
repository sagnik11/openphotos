import { useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type ReactNode, type Ref } from 'react'
import { useTranslation } from 'react-i18next'
import { Icon } from '../components/Icon'
import { formatNumber } from '../i18n/format'
import { Button } from '../ui/Button'
import { levelFor, levelOf, parseManifest, tileBounds, tileKey, tilesIn, tileUrlOf, type TileManifest } from './tiles'
import { disposeTileImage, loadTileImage, TileLoader, type TileImage, type TilesState } from './tileLoader'
import { StageNote } from './StageNote'
import {
  clampView,
  fitView,
  isZoomed,
  lerpView,
  limitsFor,
  panBy,
  spotOf,
  toggleTarget,
  viewAt,
  visibleRect,
  wheelFactor,
  wheelPixels,
  zoomTo,
  ZOOM_STEP,
  type Limits,
  type Point,
  type Size,
  type Spot,
  type View,
} from './zoom'

/** What the viewer's keys and buttons ask of the stage. */
export type ZoomControls = {
  zoomIn(): void
  zoomOut(): void
  fit(): void
  actual(): void
  /** What a double-click in the middle does at fit: to full size, or twice as large when it is shown in full size. */
  closer(): void
  /** Pans by CSS pixels when zoomed in; false (nothing done) at fit, so the key can do something else. */
  pan(dx: number, dy: number): boolean
  /** Shows what another stage shows; null: the whole picture. `onSpot` is not called for it. */
  show(spot: Spot | null): void
}

export type SwipeDirection = 'prev' | 'next' | 'close'

type Props = {
  /** The picture to show, best first: the preview, then smaller thumbnails if it fails. Never the original. */
  sources: string[]
  alt: string
  /** The photo's full size (after orientation), when the server knows it; else the loaded picture's own. */
  size: Size | null
  placeholder: string | null
  /** The deep-zoom manifest, when the photo has a tile pyramid. Fetched only once zoomed past the preview. */
  tilesUrl: string | null
  onManifest?: (manifest: TileManifest) => void
  onZoomedChange?: (zoomed: boolean) => void
  onSwipe?: (direction: SwipeDirection) => void
  controls?: Ref<ZoomControls>
  /** Lies over the picture and moves and grows with it; what is in it is placed in parts of the picture (0% to 100%). */
  overlay?: ReactNode
  /** Without buttons of its own: whoever shows the stage has them. */
  bare?: boolean
  /** Called when the user zooms or pans, for another stage to follow; null at fit. */
  onSpot?: (spot: Spot | null) => void
  /** What to show at first; null: the whole picture. */
  startAt?: () => Spot | null
  /** How long the long edge must be able to become, in CSS pixels (`limitsFor`). */
  reach?: number
}

const reducedMotion = () => typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches
const dpr = () => (typeof devicePixelRatio === 'number' && devicePixelRatio > 0 ? devicePixelRatio : 1)
const now = () => performance.now()

/** Throttle for tile requests while the view moves: at most this often, and once more when it stops. */
const TILE_THROTTLE_MS = 100
const ANIMATION_MS = 200

type Gesture =
  | { kind: 'pan'; id: number; type: string; start: Point; startView: View; startAt: number; moved: boolean; samples: Array<{ t: number; x: number; y: number }> }
  | { kind: 'pinch'; startDistance: number; startMid: Point; startView: View }

type State = {
  view: View | null
  box: Size
  image: Size | null
  limits: Limits
  /** The width of the picture shown (the preview), in its own pixels: past this, tiles are sharper. */
  shownWidth: number
  manifest: TileManifest | null
  manifestState: 'idle' | 'loading' | 'ready' | 'failed'
  frame: number
  animation: number
  /** A zoom animation is running: tiles wait for where it ends, not the levels it passes through. */
  tweening: boolean
  tileTimer: ReturnType<typeof setTimeout> | 0
  lastTileRun: number
  pointers: Map<number, Point>
  gesture: Gesture | null
  lastTap: { t: number; x: number; y: number } | null
  lastPointerType: string
  zoomed: boolean
  percent: number
}

/**
 * The zoomable picture of the viewer (OP-039). Fit to the stage by default; wheel, pinch, double-click or double-tap,
 * and the keys and buttons zoom, drag pans with a little momentum (none with reduced motion).
 *
 * The preview is an `<img>` moved by a CSS transform. Once zoomed past its resolution, a photo with a tile pyramid
 * gets a canvas on top that draws the tiles of the level that matches the zoom, over the preview as the low-res
 * backdrop: only the tiles on screen are fetched, at most six at a time, and requests for tiles that left the screen
 * are aborted (`TileLoader`). Lazy-loaded with the viewer, so the grid's bundle carries none of it.
 */
export default function ZoomStage(props: Props) {
  // Trying again is a new stage: this one measured a box that is no longer there.
  const [attempt, setAttempt] = useState(0)
  return <Stage key={attempt} {...props} onRetry={() => setAttempt((n) => n + 1)} />
}

function Stage({
  sources,
  alt,
  size,
  placeholder,
  tilesUrl,
  onManifest,
  onZoomedChange,
  onSwipe,
  controls,
  overlay,
  bare = false,
  onSpot,
  startAt,
  reach = 0,
  onRetry,
}: Props & { onRetry: () => void }) {
  const { t } = useTranslation()
  const boxRef = useRef<HTMLDivElement>(null)
  const imgRef = useRef<HTMLImageElement>(null)
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const overlayRef = useRef<HTMLDivElement>(null)
  const loaderRef = useRef<TileLoader<TileImage> | null>(null)
  const [failed, setFailed] = useState(0)
  const [natural, setNatural] = useState<Size | null>(null)
  /** Where the full detail of the zoomed part stands. */
  const [detail, setDetail] = useState<TilesState>('ready')
  const [percent, setPercent] = useState<number | null>(null)
  const [zoomed, setZoomed] = useState(false)
  const [atLimit, setAtLimit] = useState<'min' | 'max' | null>('min')
  const src = sources[failed]
  const knownWidth = size && size.width > 0 && size.height > 0 ? size.width : 0
  const knownHeight = knownWidth ? size!.height : 0
  const image = useMemo<Size | null>(
    () => (knownWidth ? { width: knownWidth, height: knownHeight } : natural),
    [knownWidth, knownHeight, natural],
  )

  const sized = image !== null

  const st = useRef<State>({
    view: null,
    box: { width: 0, height: 0 },
    image: null,
    limits: { fit: 1, min: 1, max: 1 },
    shownWidth: 0,
    manifest: null,
    manifestState: 'idle',
    frame: 0,
    animation: 0,
    tweening: false,
    tileTimer: 0,
    lastTileRun: 0,
    pointers: new Map(),
    gesture: null,
    lastTap: null,
    lastPointerType: 'mouse',
    zoomed: false,
    percent: 0,
  })
  const props = useRef({ tilesUrl, onManifest, onZoomedChange, onSwipe, onSpot, startAt })
  useEffect(() => {
    props.current = { tilesUrl, onManifest, onZoomedChange, onSwipe, onSpot, startAt }
  })

  /** Tiles are drawn once the picture is shown larger than the preview's own pixels. */
  const tilesActive = useCallback(() => {
    const s = st.current
    if (!props.current.tilesUrl || s.manifestState === 'failed' || !s.view || !s.image || !s.shownWidth) return false
    return s.image.width * s.view.scale * dpr() > s.shownWidth * 1.05
  }, [])

  const currentLevel = useCallback(() => {
    const s = st.current
    return levelFor(s.manifest!, s.image!.width * s.view!.scale * dpr())
  }, [])

  const draw = useCallback(() => {
    const s = st.current
    const canvas = canvasRef.current
    if (!canvas) return
    const show = tilesActive() && !!s.manifest
    canvas.hidden = !show
    if (!show) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const ratio = dpr()
    const w = Math.round(s.box.width * ratio)
    const h = Math.round(s.box.height * ratio)
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w
      canvas.height = h
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    ctx.clearRect(0, 0, s.box.width, s.box.height)
    ctx.imageSmoothingQuality = 'high'
    const m = s.manifest!
    const image = s.image!
    const view = s.view!
    const loader = loaderRef.current
    if (!loader) return
    const rect = visibleRect(view, image, s.box)
    const current = currentLevel().level
    // Coarser levels already loaded fill in while the current one arrives, if they are sharper than the preview.
    for (let level = Math.max(m.minLevel, current - 3); level <= current; level++) {
      const l = levelOf(m, level)
      if (level < current && l.width <= s.shownWidth) continue
      const qx = l.width / image.width
      const qy = l.height / image.height
      const levelRect = { left: rect.left * qx, top: rect.top * qy, right: rect.right * qx, bottom: rect.bottom * qy }
      for (const tile of tilesIn(m, l, levelRect)) {
        const key = tileKey(tile)
        if (!loader.has(key)) continue
        const bitmap = loader.get(key)!
        const b = tileBounds(m, l, tile.x, tile.y)
        ctx.drawImage(
          bitmap,
          view.x + (b.left / qx) * view.scale,
          view.y + (b.top / qy) * view.scale,
          ((b.right - b.left) / qx) * view.scale,
          ((b.bottom - b.top) / qy) * view.scale,
        )
      }
    }
  }, [tilesActive, currentLevel])

  const requestTiles = useCallback(() => {
    const s = st.current
    const loader = loaderRef.current
    if (!loader) return
    if (!tilesActive()) {
      if (s.manifestState !== 'failed') setDetail('ready')
      return loader.want([])
    }
    if (!s.manifest) {
      if (s.manifestState !== 'idle') return
      s.manifestState = 'loading'
      setDetail('loading')
      const url = props.current.tilesUrl!
      fetch(url, { credentials: 'same-origin' })
        .then((r) => (r.ok ? r.json() : null))
        .then((data) => parseManifest(data))
        .catch(() => null)
        .then((m) => {
          if (url !== props.current.tilesUrl) return
          s.manifest = m
          s.manifestState = m ? 'ready' : 'failed'
          if (!m) setDetail('failed')
          if (m) props.current.onManifest?.(m)
          requestTiles()
          draw()
        })
      return
    }
    const m = s.manifest
    const l = currentLevel()
    const rect = visibleRect(s.view!, s.image!, s.box)
    const qx = l.width / s.image!.width
    const qy = l.height / s.image!.height
    const tiles = tilesIn(m, l, { left: rect.left * qx, top: rect.top * qy, right: rect.right * qx, bottom: rect.bottom * qy })
    loader.want(tiles.map((tile) => ({ key: tileKey(tile), url: tileUrlOf(m, tile) })))
    // What the loader has asked of the network, for the request-pattern tests (e2e/viewer.spec.ts).
    const box = boxRef.current
    if (box) {
      box.dataset.tileLevel = String(l.level)
      box.dataset.tilesStarted = String(loader.stats.started)
      box.dataset.tilesAborted = String(loader.stats.aborted)
      box.dataset.tilesMaxInflight = String(loader.stats.maxInflight)
    }
  }, [tilesActive, currentLevel, draw])

  const scheduleTiles = useCallback(() => {
    const s = st.current
    if (s.tileTimer) return
    const wait = Math.max(0, TILE_THROTTLE_MS - (now() - s.lastTileRun))
    s.tileTimer = setTimeout(() => {
      s.tileTimer = 0
      if (s.tweening) return
      s.lastTileRun = now()
      requestTiles()
    }, wait)
  }, [requestTiles])

  /** Writes the view to the DOM (and the canvas), at most once a frame. */
  const render = useCallback(() => {
    const s = st.current
    s.frame = 0
    const img = imgRef.current
    if (!img || !s.view || !s.image) return
    const { view, limits, image } = s
    img.style.width = `${image.width * limits.fit}px`
    img.style.height = `${image.height * limits.fit}px`
    img.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale / limits.fit})`
    const over = overlayRef.current
    if (over) {
      // By its size, not a scale: lines and words in it keep theirs.
      over.style.width = `${image.width * view.scale}px`
      over.style.height = `${image.height * view.scale}px`
      over.style.transform = `translate(${view.x}px, ${view.y}px)`
    }
    const nowZoomed = isZoomed(view, limits)
    if (nowZoomed !== s.zoomed) {
      s.zoomed = nowZoomed
      setZoomed(nowZoomed)
      props.current.onZoomedChange?.(nowZoomed)
    }
    const p = Math.round(view.scale * 100)
    if (p !== s.percent) {
      s.percent = p
      setPercent(p)
    }
    setAtLimit(view.scale <= limits.min * 1.001 ? 'min' : view.scale >= limits.max * 0.999 ? 'max' : null)
    boxRef.current?.setAttribute('data-scale', view.scale.toFixed(4))
    boxRef.current?.setAttribute('data-ready', 'true')
    draw()
    scheduleTiles()
  }, [draw, scheduleTiles])

  const setView = useCallback(
    (view: View) => {
      const s = st.current
      if (!s.image) return
      s.view = clampView(view, s.image, s.box, s.limits)
      if (!s.frame) s.frame = requestAnimationFrame(render)
      props.current.onSpot?.(isZoomed(s.view, s.limits) ? spotOf(s.view, s.image, s.box) : null)
    },
    [render],
  )

  const stopMotion = useCallback(() => {
    const s = st.current
    if (s.animation) cancelAnimationFrame(s.animation)
    s.animation = 0
    s.tweening = false
  }, [])

  const animateTo = useCallback(
    (target: View) => {
      const s = st.current
      stopMotion()
      if (!s.view || reducedMotion()) return setView(target)
      const from = s.view
      const start = now()
      s.tweening = true
      const step = () => {
        const p = Math.min(1, (now() - start) / ANIMATION_MS)
        // The last frame lets the tiles for the final view be asked for.
        if (p >= 1) s.tweening = false
        setView(lerpView(from, target, 1 - (1 - p) ** 3))
        s.animation = p < 1 ? requestAnimationFrame(step) : 0
      }
      s.animation = requestAnimationFrame(step)
    },
    [setView, stopMotion],
  )

  /** A fling after a drag: the speed decays by friction; none with reduced motion. */
  const fling = useCallback(
    (vx: number, vy: number) => {
      const s = st.current
      stopMotion()
      if (reducedMotion()) return
      const cap = 2.5
      let x = Math.max(-cap, Math.min(cap, vx))
      let y = Math.max(-cap, Math.min(cap, vy))
      if (Math.hypot(x, y) < 0.15) return
      let last = now()
      const step = () => {
        const t = now()
        const dt = Math.min(32, t - last)
        last = t
        if (!s.view || !s.image) return
        const before = s.view
        setView({ ...before, x: before.x + x * dt, y: before.y + y * dt })
        const decay = 0.994 ** dt
        x *= decay
        y *= decay
        s.animation = Math.hypot(x, y) > 0.02 ? requestAnimationFrame(step) : 0
      }
      s.animation = requestAnimationFrame(step)
    },
    [setView, stopMotion],
  )

  const toggleAt = useCallback(
    (at: Point) => {
      const s = st.current
      if (!s.view || !s.image) return
      const target = toggleTarget(s.view, s.limits)
      animateTo(target === s.limits.fit ? fitView(s.image, s.box, s.limits) : zoomTo(s.view, target, at, s.image, s.box, s.limits))
    },
    [animateTo],
  )

  /** Fits again when the stage or the picture changes size; keeps the zoom and position otherwise. */
  const layout = useCallback(() => {
    const s = st.current
    const box = boxRef.current
    if (!box || !image) return
    const rect = box.getBoundingClientRect()
    s.box = { width: rect.width, height: rect.height }
    if (s.box.width <= 0 || s.box.height <= 0) return
    // Not `s.zoomed`, which is a frame late: a stage that opens zoomed in is measured twice before its first frame.
    const wasZoomed = s.view !== null && isZoomed(s.view, s.limits)
    s.image = image
    s.limits = limitsFor(image, s.box, !!props.current.tilesUrl && s.manifestState !== 'failed', reach)
    const start = s.view === null ? props.current.startAt?.() : null
    if (start) s.view = viewAt(start, image, s.box, s.limits)
    else s.view = wasZoomed && s.view ? clampView(s.view, image, s.box, s.limits) : fitView(image, s.box, s.limits)
    if (!s.frame) s.frame = requestAnimationFrame(render)
  }, [image, reach, render])

  useEffect(() => {
    layout()
    const box = boxRef.current
    if (!box) return
    if (typeof ResizeObserver === 'function') {
      const ro = new ResizeObserver(() => layout())
      ro.observe(box)
      return () => ro.disconnect()
    }
    window.addEventListener('resize', layout)
    return () => window.removeEventListener('resize', layout)
  }, [layout])

  // An overlay that comes later is put in its place at once.
  const overlaid = !!overlay
  useLayoutEffect(() => {
    if (overlaid) render()
  }, [overlaid, sized, render])

  // The loader lives as long as the stage (one photo); everything in flight is aborted when it goes.
  useEffect(() => {
    const s = st.current
    const loader = new TileLoader<TileImage>({
      load: loadTileImage,
      dispose: disposeTileImage,
      onLoad: () => {
        if (!s.frame) s.frame = requestAnimationFrame(render)
      },
      onState: setDetail,
    })
    loaderRef.current = loader
    return () => {
      loader.destroy()
      loaderRef.current = null
      if (s.frame) cancelAnimationFrame(s.frame)
      if (s.animation) cancelAnimationFrame(s.animation)
      if (s.tileTimer) clearTimeout(s.tileTimer)
      s.frame = 0
      s.animation = 0
      s.tileTimer = 0
    }
  }, [render])

  // Pointer, wheel and double-click handling, as native listeners (the wheel must not be passive).
  useEffect(() => {
    const box = boxRef.current
    if (!box) return
    const s = st.current
    const local = (e: { clientX: number; clientY: number }): Point => {
      const r = box.getBoundingClientRect()
      return { x: e.clientX - r.left, y: e.clientY - r.top }
    }
    const pinchOf = () => {
      const [a, b] = [...s.pointers.values()]
      return { distance: Math.hypot(a!.x - b!.x, a!.y - b!.y), mid: { x: (a!.x + b!.x) / 2, y: (a!.y + b!.y) / 2 } }
    }
    const startPan = (id: number, type: string, at: Point) => {
      s.gesture = { kind: 'pan', id, type, start: at, startView: s.view!, startAt: now(), moved: false, samples: [{ t: now(), ...at }] }
    }

    function onPointerDown(e: PointerEvent) {
      if (e.pointerType === 'mouse' && e.button !== 0) return
      // A link over the picture gets its own click.
      if (e.target instanceof Element && e.target.closest('.zoom-overlay a')) return
      if (!s.view || !s.image) return
      s.lastPointerType = e.pointerType
      stopMotion()
      box!.setPointerCapture?.(e.pointerId)
      s.pointers.set(e.pointerId, local(e))
      if (s.pointers.size === 1) startPan(e.pointerId, e.pointerType, local(e))
      else if (s.pointers.size === 2) {
        const { distance, mid } = pinchOf()
        s.gesture = { kind: 'pinch', startDistance: Math.max(1, distance), startMid: mid, startView: s.view }
      }
    }

    function onPointerMove(e: PointerEvent) {
      if (!s.pointers.has(e.pointerId) || !s.view || !s.image) return
      const at = local(e)
      s.pointers.set(e.pointerId, at)
      const g = s.gesture
      if (!g) return
      if (g.kind === 'pinch' && s.pointers.size >= 2) {
        const { distance, mid } = pinchOf()
        const scale = (g.startView.scale * distance) / g.startDistance
        // The image point that was under the fingers' midpoint stays under it as they move apart and together.
        const u = (g.startMid.x - g.startView.x) / g.startView.scale
        const v = (g.startMid.y - g.startView.y) / g.startView.scale
        const s1 = Math.min(s.limits.max, Math.max(s.limits.min, scale))
        setView({ scale: s1, x: mid.x - u * s1, y: mid.y - v * s1 })
        return
      }
      if (g.kind !== 'pan' || g.id !== e.pointerId) return
      const dx = at.x - g.start.x
      const dy = at.y - g.start.y
      if (Math.hypot(dx, dy) > 6) g.moved = true
      g.samples.push({ t: now(), ...at })
      if (g.samples.length > 8) g.samples.shift()
      if (isZoomed(g.startView, s.limits)) setView(panBy(g.startView, dx, dy, s.image, s.box, s.limits))
    }

    function onPointerUp(e: PointerEvent) {
      if (!s.pointers.has(e.pointerId)) return
      const at = local(e)
      s.pointers.delete(e.pointerId)
      const g = s.gesture
      if (g?.kind === 'pinch') {
        // One finger left on the glass carries on as a pan from where the pinch left the picture.
        const rest = [...s.pointers.entries()][0]
        if (rest) startPan(rest[0], e.pointerType, rest[1])
        else s.gesture = null
        return
      }
      s.gesture = null
      if (!g || g.kind !== 'pan' || g.id !== e.pointerId || e.type === 'pointercancel') return
      const dx = at.x - g.start.x
      const dy = at.y - g.start.y
      if (isZoomed(g.startView, s.limits)) {
        const recent = g.samples.filter((p) => now() - p.t < 100)
        const first = recent[0]
        const last = recent[recent.length - 1]
        if (g.moved && first && last && last.t > first.t) fling((last.x - first.x) / (last.t - first.t), (last.y - first.y) / (last.t - first.t))
      } else if (g.type !== 'mouse' && g.moved) {
        // Swipes at fit: left and right step through the photos, down closes.
        if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy) * 1.5) props.current.onSwipe?.(dx < 0 ? 'next' : 'prev')
        else if (dy > 80 && dy > Math.abs(dx) * 1.5) props.current.onSwipe?.('close')
      }
      if (g.type !== 'mouse' && !g.moved && now() - g.startAt < 300) {
        const tap = s.lastTap
        if (tap && now() - tap.t < 320 && Math.hypot(tap.x - at.x, tap.y - at.y) < 30) {
          s.lastTap = null
          toggleAt(at)
        } else s.lastTap = { t: now(), ...at }
      }
    }

    function onDoubleClick(e: MouseEvent) {
      // Touch screens get their double-tap above; some browsers also send a dblclick for it.
      if (s.lastPointerType !== 'mouse' && s.lastPointerType !== 'pen') return
      e.preventDefault()
      toggleAt(local(e))
    }

    function onWheel(e: WheelEvent) {
      if (!s.view || !s.image) return
      e.preventDefault()
      stopMotion()
      const factor = wheelFactor(wheelPixels(e, s.box.height), e.ctrlKey)
      setView(zoomTo(s.view, s.view.scale * factor, local(e), s.image, s.box, s.limits))
    }

    box.addEventListener('pointerdown', onPointerDown)
    box.addEventListener('pointermove', onPointerMove)
    box.addEventListener('pointerup', onPointerUp)
    box.addEventListener('pointercancel', onPointerUp)
    box.addEventListener('dblclick', onDoubleClick)
    box.addEventListener('wheel', onWheel, { passive: false })
    return () => {
      box.removeEventListener('pointerdown', onPointerDown)
      box.removeEventListener('pointermove', onPointerMove)
      box.removeEventListener('pointerup', onPointerUp)
      box.removeEventListener('pointercancel', onPointerUp)
      box.removeEventListener('dblclick', onDoubleClick)
      box.removeEventListener('wheel', onWheel)
    }
  }, [setView, stopMotion, fling, toggleAt])

  const centre = (): Point => ({ x: st.current.box.width / 2, y: st.current.box.height / 2 })
  const zoomBy = (factor: number) => {
    const s = st.current
    if (!s.view || !s.image) return
    const target = zoomTo(s.view, s.view.scale * factor, centre(), s.image, s.box, s.limits)
    animateTo(Math.abs(target.scale - s.limits.fit) < 1e-6 ? fitView(s.image, s.box, s.limits) : target)
  }
  const api: ZoomControls = {
    zoomIn: () => zoomBy(ZOOM_STEP),
    zoomOut: () => zoomBy(1 / ZOOM_STEP),
    fit() {
      const s = st.current
      if (s.image) animateTo(fitView(s.image, s.box, s.limits))
    },
    actual() {
      const s = st.current
      if (s.view && s.image) animateTo(zoomTo(s.view, 1, centre(), s.image, s.box, s.limits))
    },
    closer: () => toggleAt(centre()),
    pan(dx, dy) {
      const s = st.current
      if (!s.view || !s.image || !isZoomed(s.view, s.limits)) return false
      animateTo(panBy(s.view, dx, dy, s.image, s.box, s.limits))
      return true
    },
    show(spot) {
      const s = st.current
      if (!s.image || !s.view) return
      stopMotion()
      s.view = spot ? viewAt(spot, s.image, s.box, s.limits) : fitView(s.image, s.box, s.limits)
      if (!s.frame) s.frame = requestAnimationFrame(render)
    },
  }
  useImperativeHandle(controls, () => api)

  const retryDetail = () => {
    const s = st.current
    if (s.manifestState === 'failed') {
      s.manifestState = 'idle'
      requestTiles()
    } else loaderRef.current?.retry()
  }

  const backdrop = placeholder ? { backgroundImage: `url("${placeholder}")` } : undefined
  if (!src) {
    return (
      // Its own element: the stage's captures the pointer, and the button would get no clicks.
      <div key="failed" className="lightbox-media lightbox-state" style={backdrop}>
        <div className="lightbox-message" role="alert">
          <p>{t('viewer.loadFailed')}</p>
          <Button onClick={onRetry}>{t('error.retry')}</Button>
        </div>
      </div>
    )
  }
  const percentText = percent === null ? '' : formatNumber(percent / 100, { style: 'percent', maximumFractionDigits: 0 })
  return (
    <>
      <div
        key="stage"
        ref={boxRef}
        className="lightbox-media zoom-stage"
        data-zoomed={zoomed ? 'true' : 'false'}
        style={backdrop && !natural ? backdrop : undefined}
      >
        <img
          ref={imgRef}
          key={src}
          src={src}
          alt={alt}
          decoding="async"
          draggable={false}
          className={sized ? 'zoom-image' : 'zoom-image zoom-image--unsized'}
          onLoad={(e) => {
            const img = e.currentTarget
            const s = st.current
            s.shownWidth = img.naturalWidth
            setNatural({ width: img.naturalWidth, height: img.naturalHeight })
            if (s.view && !s.frame) s.frame = requestAnimationFrame(render)
          }}
          onError={() => {
            setNatural(null)
            setFailed((n) => n + 1)
          }}
        />
        <canvas ref={canvasRef} className="zoom-tiles" aria-hidden="true" hidden />
        {overlay && sized && (
          <div ref={overlayRef} className="zoom-overlay">
            {overlay}
          </div>
        )}
      </div>
      {!natural ? (
        <StageNote key="picture" text={t('viewer.loading')} />
      ) : detail === 'loading' ? (
        <StageNote key="detail" text={t('viewer.loadingDetail')} />
      ) : (
        detail === 'failed' && <StageNote key="detail-failed" text={t('viewer.detailFailed')} onRetry={retryDetail} />
      )}
      {sized && !bare && (
        <div className="zoom-controls" role="group" aria-label={t('viewer.zoom.group')}>
          <Button iconOnly variant="ghost" aria-label={t('viewer.zoom.out')} aria-disabled={atLimit === 'min'} onClick={() => api.zoomOut()}>
            <Icon name="zoom-out" />
          </Button>
          <button
            type="button"
            className="zoom-percent"
            aria-label={t('viewer.zoom.toggle', { percent: percentText })}
            onClick={() => (zoomed ? api.fit() : api.actual())}
          >
            {percentText}
          </button>
          <Button iconOnly variant="ghost" aria-label={t('viewer.zoom.in')} aria-disabled={atLimit === 'max'} onClick={() => api.zoomIn()}>
            <Icon name="zoom-in" />
          </Button>
          <Button iconOnly variant="ghost" aria-label={t('viewer.zoom.fit')} aria-disabled={!zoomed} onClick={() => api.fit()}>
            <Icon name="fit" />
          </Button>
        </div>
      )}
    </>
  )
}
