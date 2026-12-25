/**
 * Zoom and pan geometry for the viewer (OP-039), as pure functions so they are tested without a browser.
 *
 * Image space is the photo's own pixels (its full size, from the asset row or the manifest); the box is the stage
 * in CSS pixels. A `View` maps one to the other: `scale` CSS pixels per image pixel, `x`/`y` the box position of the
 * image's top left corner. `scale` 1 is 100 %: one image pixel per CSS pixel.
 */
export type Size = { width: number; height: number }
export type View = { scale: number; x: number; y: number }
export type Point = { x: number; y: number }
export type Limits = { fit: number; min: number; max: number }

/** Each step of +, -, the buttons and the wheel's notches. */
export const ZOOM_STEP = 1.5

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** The scale that shows the whole picture in the box, never enlarging it past 100 %. */
export function fitScale(image: Size, box: Size): number {
  if (image.width <= 0 || image.height <= 0 || box.width <= 0 || box.height <= 0) return 1
  return Math.min(box.width / image.width, box.height / image.height, 1)
}

/**
 * How far one may zoom. Never out past fit. In: to 200 % with deep-zoom tiles (full resolution is there), to 100 %
 * over the preview alone (more only magnifies the preview's pixels), and in any case at least four times fit so a
 * small picture can still be looked at closely. `reach`: as far as this, in CSS pixels of the picture's long edge,
 * because another picture beside it goes that far.
 */
export function limitsFor(image: Size, box: Size, tiled: boolean, reach = 0): Limits {
  const fit = fitScale(image, box)
  return { fit, min: fit, max: Math.max(fit * 4, tiled ? 2 : 1, reach / Math.max(image.width, image.height, 1)) }
}

/** Keeps the scale within the limits and the picture on screen: centred on an axis where it is smaller than the box. */
export function clampView(view: View, image: Size, box: Size, limits: Limits): View {
  const scale = clamp(view.scale, limits.min, limits.max)
  const w = image.width * scale
  const h = image.height * scale
  const x = w <= box.width ? (box.width - w) / 2 : clamp(view.x, box.width - w, 0)
  const y = h <= box.height ? (box.height - h) / 2 : clamp(view.y, box.height - h, 0)
  return { scale, x, y }
}

/** The whole picture, centred. */
export function fitView(image: Size, box: Size, limits: Limits): View {
  return clampView({ scale: limits.fit, x: 0, y: 0 }, image, box, limits)
}

/** Zooms to `scale` keeping the image point under `at` (box pixels) where it is. */
export function zoomTo(view: View, scale: number, at: Point, image: Size, box: Size, limits: Limits): View {
  const s = clamp(scale, limits.min, limits.max)
  const u = (at.x - view.x) / view.scale
  const v = (at.y - view.y) / view.scale
  return clampView({ scale: s, x: at.x - u * s, y: at.y - v * s }, image, box, limits)
}

export function panBy(view: View, dx: number, dy: number, image: Size, box: Size, limits: Limits): View {
  return clampView({ scale: view.scale, x: view.x + dx, y: view.y + dy }, image, box, limits)
}

/** Whether the view is zoomed in past fit (then dragging pans instead of swiping to the next photo). */
export const isZoomed = (view: View, limits: Limits) => view.scale > limits.fit * 1.001

/**
 * What a view shows, without the picture's own size: the part of the picture in the middle of the box (0 to 1), and how
 * long its long edge is on screen. The same spot of a smaller copy, or of the next shot, is as large and in the same place.
 */
export type Spot = { x: number; y: number; long: number }

export const spotOf = (view: View, image: Size, box: Size): Spot => ({
  x: (box.width / 2 - view.x) / view.scale / image.width,
  y: (box.height / 2 - view.y) / view.scale / image.height,
  long: Math.max(image.width, image.height) * view.scale,
})

export function viewAt(spot: Spot, image: Size, box: Size, limits: Limits): View {
  const scale = clamp(spot.long / Math.max(image.width, image.height), limits.min, limits.max)
  const x = box.width / 2 - spot.x * image.width * scale
  const y = box.height / 2 - spot.y * image.height * scale
  return clampView({ scale, x, y }, image, box, limits)
}

/**
 * Double-click and double-tap: from fit to 100 % (twice fit for a picture already shown at 100 %), from anything
 * else back to fit.
 */
export function toggleTarget(view: View, limits: Limits): number {
  if (isZoomed(view, limits)) return limits.fit
  return limits.fit < 1 ? 1 : Math.min(limits.max, limits.fit * 2)
}

/** The visible part of the picture, in image pixels. */
export function visibleRect(view: View, image: Size, box: Size) {
  return {
    left: clamp(-view.x / view.scale, 0, image.width),
    top: clamp(-view.y / view.scale, 0, image.height),
    right: clamp((box.width - view.x) / view.scale, 0, image.width),
    bottom: clamp((box.height - view.y) / view.scale, 0, image.height),
  }
}

export const lerpView = (a: View, b: View, t: number): View => ({
  scale: a.scale + (b.scale - a.scale) * t,
  x: a.x + (b.x - a.x) * t,
  y: a.y + (b.y - a.y) * t,
})

/** Wheel delta in pixels, whatever unit the browser reports (lines in Firefox, pages rarely). */
export function wheelPixels(e: { deltaY: number; deltaMode: number }, pageHeight: number): number {
  return e.deltaMode === 1 ? e.deltaY * 16 : e.deltaMode === 2 ? e.deltaY * pageHeight : e.deltaY
}

/** The zoom factor for a wheel turn; a trackpad pinch (ctrlKey) is finer-grained, so it moves faster per pixel. */
export const wheelFactor = (pixels: number, pinch: boolean) => Math.exp(-clamp(pixels, -200, 200) * (pinch ? 0.01 : 0.002))
