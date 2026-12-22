import { lazy, Suspense, type ComponentProps } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog } from '../ui/Dialog'
import { Loading } from '../ui/Loading'

const LocationDialog = lazy(() => import('./LocationDialog').then((m) => ({ default: m.LocationDialog })))

/** The dialog in a chunk of its own: it brings the place search and the map with it. */
export function LazyLocationDialog(props: ComponentProps<typeof LocationDialog>) {
  const { t } = useTranslation()
  return (
    <Suspense
      fallback={
        <Dialog open onClose={props.onClose} label={t('locations.action')} className="album-dialog">
          <Loading label={t('loading.dialog')} />
        </Dialog>
      }
    >
      <LocationDialog {...props} />
    </Suspense>
  )
}
