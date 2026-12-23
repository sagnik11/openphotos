import { useRef, useState, useSyncExternalStore, type ChangeEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link } from 'react-router'
import { useUser } from '../auth/session'
import { Panel } from '../pages/account/shared'
import { Button } from '../ui/Button'
import { ProgressBar } from '../export/ProgressBar'
import type { UploadEngine } from '../upload/engine'
import { supportsFolderPick } from '../upload/files'
import { formatBytes } from '../upload/format'
import { importRunner, type Counts, type ImportRunner, type ImportState, type PhotoFailure } from './runner'
import type { Scan } from './scan'

/** Names listed per problem; the rest are counted. */
const LISTED = 50

/**
 * Importing (OP-064): choose the ZIP files of an export or a folder, see what is in them, then watch the photos, their
 * details and the albums come back. Opened from the Account page and the export page.
 */
export function ImportPage({ engine }: { engine: UploadEngine | null }) {
  const { t } = useTranslation()
  return (
    <section className="content settings-page">
      <Link className="back-link" to="/account">
        {t('import.back')}
      </Link>
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('account.eyebrow')}</p>
          <h1>{t('import.title')}</h1>
        </div>
      </div>
      {engine ? (
        <Import engine={engine} />
      ) : (
        <div className="inline-alert">
          <p>{t('import.notReady')}</p>
        </div>
      )}
    </section>
  )
}

function Import({ engine }: { engine: UploadEngine }) {
  const user = useUser()
  const runner = importRunner(user.id, engine)
  const state = useSyncExternalStore(runner.subscribe, runner.getSnapshot)
  switch (state.phase) {
    case 'idle':
    case 'reading':
      return <Choose runner={runner} state={state} />
    case 'ready':
      return <Ready runner={runner} scan={state.scan} />
    default:
      return <Running runner={runner} state={state} />
  }
}

function Choose({ runner, state }: { runner: ImportRunner; state: Extract<ImportState, { phase: 'idle' | 'reading' }> }) {
  const { t } = useTranslation()
  const zips = useRef<HTMLInputElement>(null)
  const folder = useRef<HTMLInputElement>(null)
  const [failed, setFailed] = useState(false)
  const reading = state.phase === 'reading'
  const chosen = (event: ChangeEvent<HTMLInputElement>) => {
    const files = [...(event.target.files ?? [])]
    // Choosing the same files again has to be a change as well.
    event.target.value = ''
    setFailed(false)
    runner.choose(files).catch(() => setFailed(true))
  }
  return (
    <>
      <Panel id="import-what" title={t('import.whatTitle')}>
        <ul className="export-list">
          <li>{t('import.what.export')}</li>
          <li>{t('import.what.folder')}</li>
        </ul>
        <h3>{t('import.happensTitle')}</h3>
        <ul className="export-list">
          <li>{t('import.happens.duplicates')}</li>
          <li>{t('import.happens.back')}</li>
          <li>{t('import.happens.trash')}</li>
          <li>{t('import.happens.keeps')}</li>
        </ul>
      </Panel>
      <Panel id="import-choose" title={t('import.chooseTitle')}>
        <p className="panel-lead">{t('import.chooseBody')}</p>
        <div className="export-actions">
          <Button variant="primary" disabled={reading} onClick={() => zips.current?.click()}>
            {t('import.chooseZip')}
          </Button>
          {supportsFolderPick() && (
            <Button disabled={reading} onClick={() => folder.current?.click()}>
              {t('import.chooseFolder')}
            </Button>
          )}
        </div>
        <input ref={zips} type="file" accept=".zip,application/zip" multiple hidden aria-label={t('import.chooseZip')} onChange={chosen} />
        <input ref={folder} type="file" multiple hidden aria-label={t('import.chooseFolder')} onChange={chosen} {...{ webkitdirectory: '' }} />
        <div role="status">
          {reading && (
            <>
              <p className="export-total">{t('import.reading')}</p>
              {state.total > 0 && <p className="field-hint">{t('import.readingCount', { done: state.done, total: state.total })}</p>}
            </>
          )}
        </div>
        {reading && state.total > 0 && <ProgressBar value={state.done} total={state.total} label={t('import.reading')} />}
        {reading && <Button onClick={() => runner.clear()}>{t('action.cancel')}</Button>}
        {failed && (
          <p className="field-error" role="alert">
            {t('import.readFailed')}
          </p>
        )}
      </Panel>
    </>
  )
}

/** A list of names under a sentence; a long one is folded. */
function Names({ children, names }: { children: ReactNode; names: string[] }) {
  const { t } = useTranslation()
  return (
    <details className="import-names">
      <summary>{children}</summary>
      <ul>
        {names.slice(0, LISTED).map((name, i) => (
          <li key={i}>{name}</li>
        ))}
        {names.length > LISTED && <li>{t('import.more', { count: names.length - LISTED })}</li>}
      </ul>
    </details>
  )
}

function Ready({ runner, scan }: { runner: ImportRunner; scan: Scan }) {
  const { t } = useTranslation()
  const nothing = scan.photos.length === 0 && scan.albums.length === 0
  const withReason = (reason: Scan['problems'][number]['reason']) => scan.problems.filter((p) => p.reason === reason).map((p) => p.path)
  const [compressed, empty, sidecars, newer] = [withReason('compressed'), withReason('empty'), withReason('sidecar'), withReason('newer')]
  return (
    <Panel id="import-ready" title={t('import.readyTitle')}>
      <p className="export-total" role="status">
        {nothing
          ? t('import.nothing')
          : t('import.total', { count: scan.photos.length, bytes: formatBytes(scan.bytes), albums: scan.albums.length })}
      </p>
      {scan.archives.map(({ name, reason }) => (
        <div className="inline-alert" role="alert" key={name}>
          <p>
            {reason === 'incomplete'
              ? t('import.archive.incomplete', { name })
              : reason === 'not-zip'
                ? t('import.archive.notZip', { name })
                : t('import.archive.unsupported', { name })}
          </p>
        </div>
      ))}
      {scan.missingParts.map(({ parts, missing }, i) => (
        <p key={i}>{t('import.missingParts', { count: missing.length, parts, missing: missing.slice(0, 20).join(', ') })}</p>
      ))}
      {compressed.length > 0 && <Names names={compressed}>{t('import.compressed', { count: compressed.length })}</Names>}
      {newer.length > 0 && <Names names={newer}>{t('import.newer', { count: newer.length })}</Names>}
      {sidecars.length > 0 && <Names names={sidecars}>{t('import.sidecars', { count: sidecars.length })}</Names>}
      {empty.length > 0 && <Names names={empty}>{t('import.empty', { count: empty.length })}</Names>}
      {scan.ignored > 0 && <p className="field-hint">{t('import.ignored', { count: scan.ignored })}</p>}
      <div className="export-actions">
        {!nothing && (
          <Button variant="primary" onClick={() => void runner.start()}>
            {t('import.start')}
          </Button>
        )}
        <Button onClick={() => runner.clear()}>{t('import.chooseOther')}</Button>
      </div>
    </Panel>
  )
}

function Running({ runner, state }: { runner: ImportRunner; state: Extract<ImportState, { phase: 'running' | 'finished' }> }) {
  const { t } = useTranslation()
  const { scan, counts } = state
  const running = state.phase === 'running'
  const total = scan.photos.length
  const done = counts.uploaded + counts.already
  const wrong = counts.failed.length + counts.withoutFacts + counts.albumsFailed.length
  const stopped = !running && state.stopped
  const headline = running
    ? state.step === 'checking'
      ? t('import.run.checking')
      : state.step === 'uploading'
        ? t('import.run.uploading', { done, count: total })
        : t('import.run.albums', { done: counts.albums + counts.albumsFailed.length, count: scan.albums.length })
    : stopped
      ? t('import.run.stopped', { done, count: total })
      : wrong > 0
        ? t('import.run.partly', { done, count: total })
        : t('import.run.done')
  return (
    <Panel id="import-run" title={t('import.run.title')}>
      <p className="export-total" role="status">
        {headline}
      </p>
      <ProgressBar value={counts.bytes} total={scan.bytes} label={t('import.run.overall')} />
      <p className="field-hint">{t('export.run.bytes', { received: formatBytes(counts.bytes), total: formatBytes(scan.bytes) })}</p>
      <Tally counts={counts} albums={scan.albums.length} />
      {running && <p className="field-hint">{t('import.run.keepOpen')}</p>}
      <Failures failed={counts.failed} />
      {counts.withoutFacts > 0 && <p className="field-error">{t('import.run.withoutFacts', { count: counts.withoutFacts })}</p>}
      {counts.albumsFailed.length > 0 && (
        <Names names={counts.albumsFailed}>{t('import.run.albumsFailed', { count: counts.albumsFailed.length })}</Names>
      )}
      {counts.different.length > 0 && <Names names={counts.different}>{t('import.run.different', { count: counts.different.length })}</Names>}
      {(stopped || (!running && wrong > 0)) && <p className="field-hint">{t('import.run.againHint')}</p>}
      <div className="export-actions">
        {running && <Button onClick={() => runner.stop()}>{t('import.run.stop')}</Button>}
        {!running && (stopped || wrong > 0) && (
          <Button variant="primary" onClick={() => void runner.start()}>
            {stopped ? t('import.run.resume') : t('import.run.retry')}
          </Button>
        )}
        {!running && <Button onClick={() => runner.clear()}>{t('import.run.new')}</Button>}
        {!running && (
          <Link className="btn btn--secondary" to="/">
            {t('import.run.library')}
          </Link>
        )}
      </div>
    </Panel>
  )
}

function Tally({ counts, albums }: { counts: Counts; albums: number }) {
  const { t } = useTranslation()
  return (
    <ul className="export-list">
      <li>{t('import.run.uploaded', { count: counts.uploaded })}</li>
      <li>{t('import.run.already', { count: counts.already })}</li>
      {albums > 0 && <li>{t('import.run.albumsDone', { done: counts.albums, count: albums })}</li>}
    </ul>
  )
}

function Failures({ failed }: { failed: PhotoFailure[] }) {
  const { t } = useTranslation()
  if (failed.length === 0) return null
  const why = (code: PhotoFailure['code']): string => {
    switch (code) {
      case 'unreadable':
        return t('import.run.unreadable')
      case 'cancelled':
        return t('import.run.cancelled')
      case 'too-large':
        return t('upload.error.tooLarge')
      case 'bucket-refused':
        return t('upload.error.bucketRefused')
      default:
        return t(`upload.error.${code}`)
    }
  }
  return <Names names={failed.map(({ path, code }) => `${path}: ${why(code)}`)}>{t('import.run.failed', { count: failed.length })}</Names>
}
