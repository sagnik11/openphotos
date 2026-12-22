import { lazy, Suspense, type ComponentProps } from 'react'

const LocationDialog = lazy(() => import('./LocationDialog').then((m) => ({ default: m.LocationDialog })))

/** The dialog in a chunk of its own: it brings the place search and the map with it. */
export function LazyLocationDialog(props: ComponentProps<typeof LocationDialog>) {
  return (
    <Suspense fallback={null}>
      <LocationDialog {...props} />
    </Suspense>
  )
}
