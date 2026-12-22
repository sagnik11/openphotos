import { useTranslation } from 'react-i18next'
import { PlaceCredit } from '../../places/PlaceCredit'
import { Panel } from './shared'

/** What OpenPhotos is, and the credits its map and place data ask for (07 section 7). Links open only when clicked. */
export function AboutSection() {
  const { t } = useTranslation()
  const link = (href: string, text: string) => (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {text}
    </a>
  )
  return (
    <Panel id="about" title={t('about.title')}>
      <p>{t('about.body')}</p>
      <ul className="link-list">
        <li>{link('https://github.com/sagnik11/openphotos', t('about.source'))}</li>
        <li>{link('https://github.com/sagnik11/openphotos/blob/main/THIRD_PARTY_NOTICES.md', t('about.notices'))}</li>
        <li>
          {t('about.map')} {link('https://www.openstreetmap.org/copyright', t('about.osm'))}
        </li>
      </ul>
      <PlaceCredit />
    </Panel>
  )
}
