import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { Button } from '../ui/Button'
import { Dialog } from '../ui/Dialog'
import { TextField } from '../ui/Form'

/** "G then D": a date to move the focus to. `onJump` gets it as days since 1970. */
export function JumpToDate({ onJump, onClose }: { onJump: (day: number) => void; onClose: () => void }) {
  const { t } = useTranslation()
  const [date, setDate] = useState('')
  function submit(e: FormEvent) {
    e.preventDefault()
    const [year, month, day] = date.split('-').map(Number)
    onClose()
    if (year && month && day) onJump(Math.round(new Date(0).setUTCFullYear(year, month - 1, day) / 86_400_000))
  }
  return (
    <Dialog open onClose={onClose} labelledBy="jump-date-title" className="album-dialog">
      <h2 id="jump-date-title">{t('timeline.jump.title')}</h2>
      <form onSubmit={submit} noValidate>
        <TextField label={t('timeline.jump.label')} type="date" value={date} autoFocus onChange={(e) => setDate(e.target.value)} />
        <div className="dialog-actions">
          <Button variant="ghost" onClick={onClose}>
            {t('action.cancel')}
          </Button>
          <Button type="submit" variant="primary">
            {t('timeline.jump.go')}
          </Button>
        </div>
      </form>
    </Dialog>
  )
}
