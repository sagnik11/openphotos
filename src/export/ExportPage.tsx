import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router'
import { errorText } from '../auth/errors'
import { textWorks, useMl, usePeopleShown } from '../ml/state'
import { Panel } from '../pages/account/shared'
import { Button } from '../ui/Button'
import { CheckField, SelectField } from '../ui/Form'
import { LoadFailed } from '../ui/Loading'
import { formatBytes, formatEta, formatSpeed } from '../upload/format'
import { ProgressBar } from './ProgressBar'
import { MAX_SELECTION, type ExportScope } from './api'
import type { ExportRun, PartState } from './runner'
import { pickFolder, supportsFolder } from './savers'
import { useExportRunner, usePlan } from './useExport'

const GB = 1e9
/** The default finishes in about 7 minutes at 20 Mbit/s: one download is not known to survive longer than 15 on Cloudflare. */
const PART_SIZES = [0.5 * GB, GB, 2 * GB, 4 * GB, 10 * GB]
const DEFAULT_PART = GB
const HOME_BYTES_PER_SECOND = 20e6 / 8
const LONG_SECONDS = 15 * 60

/**
 * Exporting (OP-064): what is in it, how big it is and in which parts, then each part's progress. Opened from the
 * Account page (everything), an album (`?album=`) or a selection (the ids come in the navigation state).
 */
export function ExportPage({ albumName }: { albumName: (id: string) => string | null }) {
  const { t } = useTranslation()
  const [params] = useSearchParams()
  const { state } = useLocation()
  const { run, running } = useExportRunner()
  const albumId = params.get('album')
  const assetIds = (state as { assetIds?: string[] } | null)?.assetIds
  const asked: ExportScope | null = albumId
    ? { kind: 'album', albumId, name: albumName(albumId) ?? '' }
    : Array.isArray(assetIds) && assetIds.length > 0
      ? { kind: 'selection', assetIds }
      : null
  // An album or a selection is a new export, but never in the middle of another one.
  const showRun = run !== null && (running || asked === null)
  return (
    <section className="content settings-page">
      <Link className="back-link" to="/account">
        {t('export.back')}
      </Link>
      <div className="section-heading">
        <div>
          <p className="eyebrow">{t('account.eyebrow')}</p>
          <h1>{t('export.title')}</h1>
        </div>
      </div>
      {showRun && asked && <p role="status">{t('export.busy')}</p>}
      {showRun ? <Running run={run} /> : <Setup scope={asked ?? { kind: 'library' }} replaces={run !== null} />}
    </section>
  )
}

function Setup({ scope, replaces }: { scope: ExportScope; replaces: boolean }) {
  const { t } = useTranslation()
  if (scope.kind === 'selection' && scope.assetIds.length > MAX_SELECTION) {
    return (
      <div className="inline-alert" role="alert">
        <p>{t('export.tooMany', { limit: MAX_SELECTION })}</p>
      </div>
    )
  }
  return <Plan scope={scope} replaces={replaces} />
}

function Plan({ scope, replaces }: { scope: ExportScope; replaces: boolean }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { runner } = useExportRunner()
  const [partBytes, setPartBytes] = useState(DEFAULT_PART)
  const [people, setPeople] = useState(false)
  const peopleShown = usePeopleShown()
  const [text, setText] = useState(false)
  const textShown = textWorks(useMl())
  const [folderError, setFolderError] = useState(false)
  const { plan, error, loading, retry } = usePlan(scope, partBytes)
  const folders = supportsFolder()

  const begin = (folder: FileSystemDirectoryHandle | null) => {
    if (!plan) return
    runner.begin(scope, plan, folder, { people: peopleShown && people, text: textShown && text })
    void navigate('/export', { replace: true, state: null })
  }
  const beginInFolder = async () => {
    setFolderError(false)
    try {
      const folder = await pickFolder()
      if (folder) begin(folder)
    } catch {
      setFolderError(true)
    }
  }
  const seconds = partBytes / HOME_BYTES_PER_SECOND
  const minutes = Math.max(1, Math.round(seconds / 60))
  const ready = plan !== null && !loading && plan.parts.length > 0

  return (
    <>
      <Panel id="export-what" title={t(`export.scope.${scope.kind}`, { name: scope.kind === 'album' ? scope.name : '' })}>
        <h3>{t('export.included')}</h3>
        <ul className="export-list">
          <li>{t('export.includes.originals')}</li>
          <li>{t('export.includes.sidecars')}</li>
          <li>{t('export.includes.albums')}</li>
        </ul>
        <h3>{t('export.excluded')}</h3>
        <ul className="export-list">
          <li>{t('export.excludes.others')}</li>
          <li>{t('export.excludes.rest')}</li>
        </ul>
        {peopleShown && (
          <>
            <CheckField
              id="export-people"
              label={t('export.people')}
              aria-describedby="export-people-hint"
              checked={people}
              onChange={(event) => setPeople(event.target.checked)}
            />
            <p className="field-hint" id="export-people-hint">
              {t('export.peopleHint')}
            </p>
          </>
        )}
        {textShown && (
          <>
            <CheckField
              id="export-text"
              label={t('export.text')}
              aria-describedby="export-text-hint"
              checked={text}
              onChange={(event) => setText(event.target.checked)}
            />
            <p className="field-hint" id="export-text-hint">
              {t('export.textHint')}
            </p>
          </>
        )}
        <div className="inline-alert">
          <p>{t('export.privacy')}</p>
        </div>
        <p className="field-hint">
          {t('export.importHint')} <Link to="/import">{t('import.title')}</Link>
        </p>
      </Panel>
      <Panel id="export-size" title={t('export.sizeTitle')}>
        {error ? (
          <LoadFailed inline message={errorText(t, error)} onRetry={retry} />
        ) : (
          <div role="status" aria-busy={loading}>
            <p className="export-total">
              {loading || !plan
                ? t('export.counting')
                : plan.files === 0
                  ? t('export.nothing')
                  : t('export.total', { files: plan.files, bytes: formatBytes(plan.bytes), albums: plan.albums })}
            </p>
            {ready && <p>{t('export.parts', { count: plan.parts.length })}</p>}
            {plan && !loading && plan.leftOut > 0 && <p>{t('export.leftOut', { count: plan.leftOut })}</p>}
            {plan && !loading && plan.missing > 0 && <p className="field-error">{t('export.missing', { count: plan.missing })}</p>}
          </div>
        )}
        <SelectField
          id="export-part-size"
          label={t('export.partSize')}
          hint={seconds > LONG_SECONDS ? t('export.partHintLong', { minutes }) : t('export.partHint', { minutes })}
          value={String(partBytes)}
          onChange={(value) => setPartBytes(Number(value))}
          options={PART_SIZES.map((size) => ({ value: String(size), label: formatBytes(size) }))}
        />
        <p className="field-hint">{folders ? t('export.folderHint') : t('export.browserHint')}</p>
        {replaces && <p className="field-hint">{t('export.replaces')}</p>}
        {folderError && (
          <p className="field-error" role="alert">
            {t('export.folderFailed')}
          </p>
        )}
        <div className="export-actions">
          {folders && (
            <Button variant="primary" disabled={!ready} onClick={() => void beginInFolder()}>
              {t('export.startFolder')}
            </Button>
          )}
          <Button variant={folders ? 'secondary' : 'primary'} disabled={!ready} onClick={() => begin(null)}>
            {folders ? t('export.startBrowserInstead') : t('export.startBrowser')}
          </Button>
        </div>
      </Panel>
    </>
  )
}

const finished = (p: PartState) => p.status === 'done' || p.status === 'empty'

function Running({ run }: { run: ExportRun }) {
  const { t } = useTranslation()
  const { runner, running, speed } = useExportRunner()
  const [folderError, setFolderError] = useState(false)
  const count = run.parts.length
  const done = run.parts.filter(finished).length
  const failed = run.parts.filter((p) => p.status === 'failed').length
  const unsure = run.parts.filter((p) => p.status === 'unsure').length
  const sizes = run.plan.parts
  const total = sizes.reduce((sum, p) => sum + p.bytes, 0)
  const received = run.parts.reduce((sum, p, i) => sum + (finished(p) ? sizes[i]!.bytes : Math.min(p.received, sizes[i]!.bytes)), 0)
  const scope = run.scope

  /** A reload forgets the picked folder: ask for it again first. */
  const withFolder = async (go: () => void) => {
    setFolderError(false)
    if (runner.needsFolder) {
      try {
        const folder = await pickFolder()
        if (!folder) return
        runner.useFolder(folder)
      } catch {
        setFolderError(true)
        return
      }
    }
    go()
  }

  const summary = running
    ? t('export.run.progress', { done, count })
    : done === count
      ? run.method === 'folder' ? t('export.run.allSaved', { count }) : t('export.run.allSent', { count })
      : t('export.run.partly', { done, count, failed, unsure })

  return (
    <>
      <Panel id="export-run" title={t(`export.scope.${scope.kind}`, { name: scope.kind === 'album' ? scope.name : '' })}>
        <p className="export-total" role="status">
          {summary}
        </p>
        <ProgressBar value={received} total={total} label={t('export.run.overall')} />
        <p className="field-hint">
          {t('export.run.bytes', { received: formatBytes(received), total: formatBytes(total) })}
          {running && speed ? ` · ${formatSpeed(speed)} · ${formatEta((total - received) / speed)}` : ''}
        </p>
        {running && <p className="field-hint">{t('export.run.keepOpen')}</p>}
        {!running && run.method === 'browser' && done > 0 && <p className="field-hint">{t('export.run.checkDownloads')}</p>}
        {folderError && (
          <p className="field-error" role="alert">
            {t('export.folderFailed')}
          </p>
        )}
        <div className="export-actions">
          {running && <Button onClick={() => runner.stop()}>{t('export.run.stop')}</Button>}
          {!running && done < count && (
            <Button variant="primary" onClick={() => void withFolder(() => void runner.download())}>
              {t('export.run.rest', { count: count - done })}
            </Button>
          )}
          {!running && <Button onClick={() => runner.discard()}>{t('export.run.new')}</Button>}
        </div>
      </Panel>
      <Panel id="export-parts" title={t('export.run.parts')}>
        <ul className="row-list">
          {run.parts.map((part, index) => (
            <PartRow
              key={index}
              part={part}
              number={index + 1}
              count={count}
              files={sizes[index]!.files}
              bytes={sizes[index]!.bytes}
              method={run.method}
              idle={!running}
              onAgain={() => void withFolder(() => void runner.download([index + 1]))}
              onWithout={() => void withFolder(() => runner.withoutProblem(index + 1))}
            />
          ))}
        </ul>
      </Panel>
    </>
  )
}

type PartRowProps = {
  part: PartState
  number: number
  count: number
  files: number
  bytes: number
  method: ExportRun['method']
  idle: boolean
  onAgain: () => void
  onWithout: () => void
}

function PartRow({ part, number, count, files, bytes, method, idle, onAgain, onWithout }: PartRowProps) {
  const { t } = useTranslation()
  const name = t('export.part.name', { number, count })
  const file = part.fileName ?? ''
  const status = (() => {
    switch (part.status) {
      case 'todo':
        return part.reason === 'interrupted' ? t('export.part.interrupted') : t('export.part.todo')
      case 'active':
        return part.total > 0
          ? t('export.part.active', { received: formatBytes(part.received), total: formatBytes(part.total) })
          : t('export.part.preparing')
      case 'retrying':
        return t('export.part.retrying')
      case 'done':
        return method === 'folder' ? t('export.part.saved', { file }) : t('export.part.sent', { file })
      case 'unsure':
        return t('export.part.unsure', { file })
      case 'empty':
        return t('export.part.empty')
      case 'failed':
        return t(`export.part.failed.${part.reason ?? 'server'}` as never, { file: part.problem?.fileName ?? '' })
    }
  })()
  return (
    <li className="export-part">
      <div className="row-main">
        <strong>{name}</strong>
        <span className="row-sub">{t('export.part.size', { files, bytes: formatBytes(bytes) })}</span>
        <span className={part.status === 'failed' ? 'export-part__status--failed' : undefined}>{status}</span>
        {part.leaveOut.length > 0 && <span className="row-sub">{t('export.part.without', { count: part.leaveOut.length })}</span>}
        {part.status === 'active' && <ProgressBar value={part.received} total={part.total} label={name} />}
      </div>
      {idle && part.status !== 'empty' && (
        <div className="export-part__actions">
          {part.status === 'failed' && part.reason === 'file' && (
            <Button onClick={onWithout} aria-label={t('export.part.leaveOutNamed', { name })}>
              {t('export.part.leaveOut')}
            </Button>
          )}
          <Button onClick={onAgain} aria-label={part.status === 'todo' ? t('export.part.downloadNamed', { name }) : t('export.part.againNamed', { name })}>
            {part.status === 'todo' ? t('action.download') : t('export.part.again')}
          </Button>
        </div>
      )}
    </li>
  )
}
