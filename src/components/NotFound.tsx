import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { Icon } from './Icon'

export function NotFound() {
  const { t } = useTranslation()
  return (
    <section className="content">
      <div className="empty">
        <Icon name="search" />
        <h1>{t('notFound.title')}</h1>
        <p>{t('notFound.body')}</p>
        <Link to="/">{t('action.goPhotos')}</Link>
      </div>
    </section>
  )
}
