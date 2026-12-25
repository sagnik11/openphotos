import { lazy, Suspense, type ComponentProps } from 'react'
import { useTranslation } from 'react-i18next'
import { Dialog } from '../ui/Dialog'
import { Loading } from '../ui/Loading'

const TagsDialog = lazy(() => import('./TagsDialog'))

/** The dialog in a chunk of its own, as the rest of tags. */
export function LazyTagsDialog(props: ComponentProps<typeof TagsDialog>) {
  const { t } = useTranslation()
  return (
    <Suspense
      fallback={
        <Dialog open onClose={props.onClose} label={t('selection.tags')} className="album-dialog">
          <Loading label={t('loading.dialog')} />
        </Dialog>
      }
    >
      <TagsDialog {...props} />
    </Suspense>
  )
}
