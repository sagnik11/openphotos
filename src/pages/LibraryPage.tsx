import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { Link, Navigate, useNavigate, useParams, useSearchParams } from 'react-router'
import { usePhotoActions } from '../actions/usePhotoActions'
import { DeleteAlbum, LeaveAlbum, NewAlbum, RenameAlbum } from '../components/AlbumDialogs'
import { AlbumRow } from '../components/AlbumRow'
import { AlbumShareSlot } from '../components/AlbumShareSlot'
import { OwnLocationSlot } from '../components/OwnLocationSlot'
import { clickDownload } from '../download'
import { downloadForeign } from '../download/foreign'
import { AlbumUploadButton, AlbumUploadProgress, type AlbumUploads } from '../components/AlbumUpload'
import { EmptyState } from '../components/EmptyState'
import { FilterBar } from '../components/FilterBar'
import { MoveDialog } from '../components/MoveDialog'
import { Icon } from '../components/Icon'
import { DATA_COLUMNS, useListPrefs } from '../components/listColumns'
import type { ListConfig } from '../components/ListView'
import { ViewSwitcher } from '../components/ViewSwitcher'
import { useViewMode } from '../filters/viewMode'
import { PhotoGrid } from '../components/PhotoGrid'
import { SelectionBar, type BarAction } from '../components/SelectionBar'
import { Timeline } from '../components/Timeline'
import { StorageNotice } from '../components/StorageNotice'
import { SaveError } from '../components/Toast'
import { Viewer } from '../components/Viewer'
import { ViewerWait } from '../components/ViewerWait'
import type { StorageProblem } from '../upload/engine'
import type { ToastInput } from '../hooks/useToast'
import { useMapSearch, useQuerySearch } from '../hooks/useQuerySearch'
import { useViewerParam } from '../hooks/useViewerParam'
import { spotName } from '../locations/api'
import { DayLocation } from '../locations/DayLocation'
import { NO_RESULTS, ResultsLoader } from '../ml/results'
import { peopleWork, searchWorks, textWorks, useMl, usePeopleShown } from '../ml/state'
import { useSearch, type SearchAsk } from '../ml/useSearch'
import { useDaySuggestions } from '../locations/useDaySuggestions'
import { useFacets } from '../filters/facets'
import { picturesShown } from '../grid/firstPictures'
import { activeFilterCount, chipsOf, clearAll, DEFAULT_SORT, isDateSort, toServerFilter, writeFilters } from '../filters/model'
import { useFilters } from '../filters/useFilters'
import { useSelection, useSelectionShortcuts } from '../selection/useSelection'
import { JumpToDate } from '../components/JumpToDate'
import { SelectAllConfirm } from '../components/SelectAllConfirm'
import { useShortcuts } from '../keys/useShortcuts'
import { dayOf } from '../timeline/groups'
import { useSharePhoto } from '../share/useSharePhoto'
import { createSmartAlbum, smartAlbumLink, toSaved } from '../smart/api'
import { SaveSmartAlbum } from '../smart/SaveSmartAlbum'
import { SmartAlbumList } from '../smart/SmartAlbumList'
import type { LibraryQuery, LibraryStore } from '../store/types'
import { onTagsChanged } from '../tags/state'
import { isoDay, type GroupMode } from '../timeline/groups'
import { filterBody, type TimelineFilter } from '../timeline/indexLoader'
import { moveInOrder, stepAnchor, type MoveStep } from '../timeline/reorder'
import { useProcessingBatch } from '../timeline/processing'
import { useGroupMode, useTimeline } from '../timeline/useTimeline'
import type { Photo, View } from '../types'
import { VisuallyHidden } from '../ui/VisuallyHidden'
import { Button } from '../ui/Button'
import { Loading, LoadFailed } from '../ui/Loading'
import { useDelayed } from '../ui/useDelayed'
import { Menu, type MenuItem } from '../ui/Menu'
import { SegmentedControl } from '../ui/SegmentedControl'

// What the search by description has to say; its words come with it.
const SearchNote = lazy(() => import('../ml/SearchNote').then((m) => ({ default: m.SearchNote })))

export type LibraryContext = {
  store: LibraryStore
  /** The store's version: a new value re-renders the page with fresh reads. */
  version: number
  query: string
  /** The text was entered (Enter), not only typed. */
  entered?: boolean
  setToast: (toast: ToastInput) => void
  onAddPhotos: () => void
  onClearSearch: () => void
  /** Shown above the grid (the offer to upload a 0.1.0 library). */
  banner?: ReactNode
  /** Uploading straight into an album (with a server). */
  albumUploads?: AlbumUploads
  /** Set while photos cannot be added because there is no bucket to store them in. */
  storage?: StorageProblem | null
}

/**
 * The photos of one place (OP-046), or of one `person`: the page is `PlacePage` or `PersonPage`, which brings its
 * header; the place or the person is part of every filter.
 */
export type PlaceScope = { id: string; title: string; header: ReactNode; person?: boolean }

/** A smart album (OP-066): its page puts the filter in the URL, and brings the buttons under the heading. */
export type SmartScope = {
  id: string
  title: string
  tools: ReactNode
  /** The filter on screen is not the saved one. */
  changed: boolean
}

type Props = LibraryContext & { view: View; place?: PlaceScope; smart?: SmartScope }

type AlbumDialog = 'new' | 'rename' | 'delete' | 'leave' | 'move' | 'jump' | 'smart' | null

const NO_PHOTOS: Photo[] = []
const PLACE_FACETS = ['place', 'location'] as const
const PERSON_FACETS = ['people'] as const

/** The id in `?like=`: the photo that others are compared with. */
const PHOTO_ID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i

/** Dragging is for a mouse or pen: on touch a press selects, and the dialogs do the rest. */
const finePointer = () => typeof matchMedia !== 'function' || !matchMedia('(pointer: coarse)').matches

export function LibraryPage({ view, store, query, entered = false, banner, albumUploads, storage, place, smart, ...actions }: Props) {
  const { setToast } = actions
  const { t } = useTranslation()
  const navigate = useNavigate()
  const { albumId } = useParams()
  // `/shared/:albumId` is an album someone else shared with the user (SHR-5): the same grid, with what they may do.
  const album = (view === 'albums' || view === 'shared') && albumId !== undefined ? albumId : null
  const search = useQuerySearch()
  const mapSearch = useMapSearch()
  const viewer = useViewerParam()
  const [dialog, setDialog] = useState<AlbumDialog>(null)

  // The filter bar's fields and the order live in the URL (OP-037); the search text is `query` (the same `q`).
  const filters = useFilters()
  const placeId = place && !place.person ? place.id : null
  const personId = place?.person ? place.id : null
  // People are the user's own business: not a filter in somebody else's album, nor on a server without them (until it
  // has said so, a link with people in it is taken at its word).
  const ml = useMl()
  const people = usePeopleShown() && view !== 'shared'
  const byPeople = view !== 'shared' && personId === null && (!(ml.answer || ml.status === 'absent') || peopleWork(ml))
  // Tags too are the user's own.
  const tags = store.mode === 'server' && view !== 'shared'
  // What the page itself decides. "Album order" and the Album filter: an album's own page has the order and not the
  // filter. On a place's page the place is not the user's to choose, and every photo has a location.
  const urlState = filters.state
  const filterState = useMemo(
    () => ({
      ...urlState,
      sort: album === null && urlState.sort === 'album' ? DEFAULT_SORT : urlState.sort,
      albums: album === null ? urlState.albums : [],
      ...(placeId !== null && { places: [], location: null }),
      ...(!byPeople && { personIds: [], peopleMatch: 'any' as const }),
      ...(!tags && { tagIds: [], tagsMatch: 'any' as const }),
    }),
    [urlState, album, placeId, byPeople, tags],
  )
  const serverFilterKey = JSON.stringify({ ...toServerFilter(filterState), ...(placeId !== null && { placeIds: [placeId] }), ...(personId !== null && { personIds: [personId] }) })
  const sort = filterState.sort
  const listQuery = useMemo<LibraryQuery>(
    () => ({ view, album, query, filter: JSON.parse(serverFilterKey) as LibraryQuery['filter'], sort }),
    [view, album, query, serverFilterKey, sort],
  )
  // The Albums view lists album cards; a photo grid only appears once an album is chosen.
  const albumList = view === 'albums' && album === null

  // On a server, Photos, Favorites and albums are the justified timeline (OP-035): the whole filtered index at once,
  // rows and thumbnails only near the viewport. A server without the index (or the browser-only library) pages the grid.
  const names = albumList ? null : store.timeline(listQuery)
  // Where the server can look at what is in the photos, the search text describes them too (a smart album's text is
  // part of its saved filter, which knows names only), and Photos can show the ones that look like another (`like`).
  const [params] = useSearchParams()
  const liked = params.get('like')
  const like = view === 'photos' && !place && !smart && !query && names && liked && PHOTO_ID.test(liked) ? liked : null
  const text = query.trim().replace(/\s+/g, ' ')
  const canAsk = names !== null && !smart && !!store.takeFound
  const canDescribe = canAsk && searchWorks(ml)
  // The text in photos can be searched without that, too.
  const canSearch = canDescribe || (canAsk && textWorks(ml))
  const ask = useMemo<SearchAsk | null>(() => (like ? (canDescribe ? { similarTo: like } : null) : canSearch && text ? { text } : null), [canDescribe, canSearch, like, text])
  const scope = useMemo<TimelineFilter>(() => ({ ...listQuery.filter, favorite: view === 'favorites', albumId: album }), [listQuery, view, album])
  const [openedWith] = useState(text)
  const looked = useSearch(store, ask, scope, entered || text === openedWith)
  const ranked = ask !== null || like !== null
  const loader = looked.found ?? (like ? NO_RESULTS : names)
  // The user's photos without a location (OP-047): by day, unless they chose otherwise here.
  const unlocated = view === 'photos' && store.canEditDates && filterState.location === 'without'
  const [mode, setMode] = useGroupMode(unlocated ? 'unlocated' : view)
  // Name and size orders are one flat run of rows: day headers would split it at random.
  const dateSort = isDateSort(sort) && !ranked
  // Timeline, list or bento (OP-038), from the URL or what this kind of page showed last. The list has no groups;
  // bento groups by month.
  const [chosenView, setViewMode] = useViewMode(albumList ? 'albumList' : view)
  // What a search found is in the usual grid, in groups. While it is being typed the names are listed as ever.
  const inGroups = loader instanceof ResultsLoader
  const viewMode = ranked ? 'timeline' : chosenView
  const [listPrefs, setListPrefs] = useListPrefs()
  const groupMode = inGroups ? 'day' : !dateSort || viewMode === 'list' ? 'flat' : viewMode === 'bento' ? 'month' : mode
  // Each day then offers the place its other photos were taken at. Days of an upload order say nothing about that.
  const placeDays = unlocated && viewMode === 'timeline' && groupMode === 'day' && sort.startsWith('taken')
  const daySuggestions = useDaySuggestions(store, placeDays)
  const timeline = useTimeline(loader, groupMode, undefined, viewMode === 'timeline' ? 'justified' : viewMode, listPrefs.compact, placeDays)
  const timelineOn = loader !== null && timeline.status !== 'unsupported'
  const snapshot = timeline.snapshot
  const shownResults = timeline.source instanceof ResultsLoader ? timeline.source : null
  const groups = useMemo(
    () => (shownResults ? { name: (id: string) => t(`search.${shownResults.groups.get(id) ?? 'best'}`), select: t('search.selectGroup') } : undefined),
    [shownResults, t],
  )
  // Another search starts at its top, unless it is the one the page opened with.
  const asked = ask && JSON.stringify(ask)
  const lastAsked = useRef(asked)
  useEffect(() => {
    if (!asked) lastAsked.current = null
    if (!asked || !inGroups || lastAsked.current === asked) return
    lastAsked.current = asked
    window.scrollTo({ top: 0, behavior: 'instant' as ScrollBehavior })
  }, [inGroups, asked])
  const isFavorite = useCallback(
    (id: string) => {
      const at = snapshot.positionOf(id)
      return at < 0 ? undefined : snapshot.isFavorite(at)
    },
    [snapshot],
  )
  const photoActions = usePhotoActions(store, setToast, { isFavorite: timelineOn ? isFavorite : undefined })

  useEffect(() => {
    if (!timelineOn) store.open(listQuery)
  }, [store, listQuery, timelineOn])
  const list = store.list(listQuery)
  const visible = timelineOn ? NO_PHOTOS : list.photos
  const albums = store.albums()
  const albumInfo = album !== null ? store.album(album) : undefined
  // Until a shared album's details arrive, offer only what every recipient may do.
  const role = albumInfo?.role ?? (view === 'shared' ? 'viewer' : 'owner')
  const owned = role === 'owner'
  const contributor = role === 'contributor'
  const shared = store.sharedAlbums()
  // The viewer shows whatever the library says about this id, so it can never go stale.
  // If the photo is removed (or the id is unknown), `active` is undefined and no viewer shows.
  const active = viewer.openId ? store.photo(viewer.openId) : undefined
  // Previous and next: across the whole timeline (its index), or the pages loaded so far.
  const activeIndex = active ? (timelineOn ? snapshot.find(active.id) : visible.findIndex((p) => p.id === active.id)) : -1
  const total = timelineOn ? snapshot.count : visible.length
  const idAt = (i: number) => (timelineOn ? snapshot.idAt(i) : visible[i]!.id)
  const prevId = activeIndex > 0 ? idAt(activeIndex - 1) : undefined
  const nextId = activeIndex >= 0 && activeIndex < total - 1 ? idAt(activeIndex + 1) : undefined

  // The selection is by id: over the whole index on the timeline (Ctrl+A selects every item, loaded or not), else over
  // what is loaded; another view or album starts a new one. A filter or a search keeps it: what the filter hides stays
  // selected (and counted as hidden) and comes back when the filter is removed.
  const order = useMemo(() => (timelineOn ? () => snapshot.order() : visible.map((p) => p.id)), [timelineOn, snapshot, visible])
  const selection = useSelection(order, `${view}\u0000${album ?? place?.id ?? smart?.id ?? ''}`)

  // Live counts for the filter bar, for the same filter as the timeline (without the order).
  const facetBody = useMemo(
    () =>
      timelineOn && loader
        ? // The counts cannot follow a description: they are of all the photos the filters leave.
          filterBody({ ...listQuery.filter, favorite: view === 'favorites', albumId: album, q: (!ranked && query) || null }, { sort: false })
        : null,
    [timelineOn, loader, listQuery, view, album, query, ranked],
  )
  const facets = useFacets(facetBody)
  const { retry: countAgain } = facets
  useEffect(() => onTagsChanged(countAgain), [countAgain])
  // No pictures to wait for: a list that failed or is empty, or the album cards.
  const noPictures = albumList || (timelineOn ? timeline.status === 'error' || (!!timeline.layout && total === 0) : list.error)
  useEffect(() => {
    if (noPictures) picturesShown()
  }, [noPictures])
  const filtering = activeFilterCount(filterState) > 0

  // A link with values that cannot be read: say so once, and show the URL of what was kept.
  const { invalid, set: setFilters } = filters
  useEffect(() => {
    if (!invalid) return
    setToast(t('filters.invalidLink'))
    setFilters((s) => s, { replace: true })
  }, [invalid, setFilters, setToast, t])
  useSelectionShortcuts(selection, !albumList && total > 0 && !active && dialog === null)

  // A deep link to a photo that is not loaded yet; and paging on in the viewer as it nears the end.
  useEffect(() => {
    if (!viewer.openId || active) return
    if (timelineOn) void store.loadPhotos([viewer.openId])
    else store.requestPhoto(viewer.openId)
  }, [store, viewer.openId, active, timelineOn])
  const nearEnd = !timelineOn && activeIndex >= 0 && activeIndex >= visible.length - 3
  useEffect(() => {
    if (nearEnd && list.hasMore) store.loadMore(listQuery)
  }, [store, nearEnd, list.hasMore, listQuery])
  // On the timeline the viewer's neighbours may not have rows yet: fetch a few either side, so stepping is instant.
  useEffect(() => {
    if (!timelineOn || activeIndex < 0) return
    const ids: string[] = []
    for (let i = Math.max(0, activeIndex - 3); i <= Math.min(snapshot.count - 1, activeIndex + 3); i++) ids.push(snapshot.idAt(i))
    void store.loadPhotos(ids)
  }, [store, timelineOn, snapshot, activeIndex])
  /** Steps the viewer once the target's row is there (a far jump, Home or End, may need a fetch). */
  const stepTo = (id: string | undefined) => {
    if (!id) return
    if (store.photo(id)) return viewer.step(id)
    void store.loadPhotos([id]).then(() => viewer.step(id))
  }

  useEffect(
    () =>
      store.onNotice((notice) => {
        setToast(t(`library.notice.${notice}`))
      }),
    [store, setToast, t],
  )

  const sharing = useSharePhoto(setToast)

  const title = like ? t('search.like.title') : place ? place.title : smart ? smart.title : album !== null ? (store.albumName(album) ?? t(view === 'shared' ? 'nav.shared' : 'nav.albums')) : t(`nav.${view}`)
  const count = albumList ? albums.length : timelineOn && timeline.layout ? snapshot.count : (list.total ?? visible.length)
  const server = store.mode === 'server'
  const processing = useProcessingBatch(timeline.snapshot, timeline.source)
  // "0 photos" is an answer: until there is one, the heading says it is waiting (or nothing, when loading failed).
  const meta = store.metaState()
  const countFailed = albumList ? meta === 'failed' : timelineOn ? timeline.status === 'error' && !timeline.layout : list.error && visible.length === 0
  const nothingYet = timelineOn && looked.pending && snapshot.count === 0
  const counted = nothingYet ? false : albumList ? meta === 'ready' : timelineOn ? !!timeline.layout && !timeline.pending : !list.loading && !countFailed
  const counting = useDelayed(!counted && !countFailed)
  // Renaming, the cover, deleting and sharing are the owner's; a contributor adds and removes their own photos.
  const editAlbums = store.canEditAlbums && owned
  const addPhotos = store.canEditAlbums && (owned || contributor)
  const albumBase = view === 'shared' ? '/shared' : '/albums'

  const selected = selection.ids
  const clear = selection.clear
  // Album order is changed by the owner and contributors, on the whole album: with a filter on, what "before this
  // one" means among the hidden photos would be a guess.
  const inAlbumOrder = timelineOn && album !== null && sort === 'album' && (owned || contributor)
  const canReorder = inAlbumOrder && !filtering && !query
  const [moveSaid, setMoveSaid] = useState('')
  /** Moves photos in front of `before` and says where they are now. */
  const reorder = (ids: string[], before: string | null) => {
    const wanted = new Set(ids)
    const next = moveInOrder(snapshot.order(), wanted, before)
    const said = t('albums.order.moved', { position: next.findIndex((id) => wanted.has(id)) + 1, total: next.length })
    // A refusal shows the store's notice and puts the order back.
    void store.reorderAlbum(album!, ids, before).catch(() => {})
    setMoveSaid(said)
    return said
  }
  const moveStep = (step: MoveStep) => {
    const order = snapshot.order()
    const before = stepAnchor(order, new Set(selected), step)
    if (before === undefined) return t('albums.order.atEnd')
    // In their order in the album, not the order they were selected in.
    const wanted = new Set(selected)
    return reorder(order.filter((id) => wanted.has(id)), before)
  }
  const barActions: BarAction[] = []
  /** Lives in somebody else's library: not the user's to favorite, file in an album, change or trash. */
  const isForeign = (id: string) => {
    if (!timelineOn) return false
    const at = snapshot.positionOf(id)
    return at >= 0 ? snapshot.isForeign(at) : (store.photo(id)?.server?.ownerName ?? null) !== null
  }
  /**
   * What the actions for one's own photos act on, of these. In an album: all of them, or nothing when one is somebody
   * else's. Everywhere else the photos of others are the shared library's, and are left out.
   */
  const actOn = (ids: string[]) => {
    const own = ids.filter((id) => !isForeign(id))
    if (own.length === ids.length) return ids
    return album === null ? own : []
  }
  const own = actOn(selected)
  const foreignSelected = own.length < selected.length
  const leftOut = album === null ? selected.length - own.length : 0
  const mine = owned && own.length > 0
  if (selected.length > 0) {
    const allFavorite = photoActions.allFavorite(own)
    // Someone else's photos cannot be favorited, filed in the user's albums or moved to the trash.
    if (mine) {
      barActions.push({
        id: 'favorite',
        label: allFavorite ? t('selection.unfavorite') : t('action.favorite'),
        icon: 'heart',
        busy: photoActions.busy('favorite'),
        onSelect: () => void photoActions.favorite(own),
      })
    }
    if (editAlbums && (album !== null || own.length > 0)) {
      barActions.push({ id: 'album', label: t('selection.addToAlbum'), icon: 'album', onSelect: () => photoActions.addToAlbum(album === null ? own : selected, clear) })
    }
    if (contributor && album !== null) {
      // A contributor takes out only what they added: enabled when every selected photo is theirs.
      const foreign = foreignSelected || selected.some((id) => store.photo(id)?.server?.ownerName)
      barActions.push({
        id: 'remove-from-album',
        label: t('selection.removeFromAlbum'),
        icon: 'album-remove',
        disabled: foreign,
        busy: photoActions.busy('remove'),
        hint: t('shared.removeOwnOnly'),
        onSelect: () => void photoActions.removeFromAlbum(album, selected, clear),
      })
    }
    if (editAlbums && album !== null) {
      barActions.push({
        id: 'remove-from-album',
        label: t('selection.removeFromAlbum'),
        icon: 'album-remove',
        busy: photoActions.busy('remove'),
        onSelect: () => void photoActions.removeFromAlbum(album, selected, clear),
      })
      if (selected.length === 1) {
        barActions.push({ id: 'cover', label: t('albums.setCover'), icon: 'star', busy: photoActions.busy('cover'), onSelect: () => void photoActions.setCover(album, selected[0]!, clear) })
      }
    }
    if (canReorder) {
      barActions.push({ id: 'move', label: t('albums.order.move'), icon: 'move', onSelect: () => setDialog('move') })
    }
    if (mine && store.canEditDates) {
      barActions.push({ id: 'edit-date', label: t('selection.editDate'), icon: 'calendar', busy: photoActions.busy('date'), onSelect: () => photoActions.editDate(own, clear) })
    }
    if (mine && store.canEditDates) {
      barActions.push({ id: 'set-location', label: t('locations.action'), icon: 'place', busy: photoActions.busy('location'), onSelect: () => photoActions.setLocation(own, clear) })
    }
    if (server && mine) {
      barActions.push({ id: 'tags', label: t('selection.tags'), icon: 'tag', onSelect: () => photoActions.editTags(own, clear) })
    }
    if (server) {
      barActions.push({ id: 'download', label: t('action.download'), icon: 'download', busy: photoActions.busy('download'), onSelect: () => void photoActions.download(selected) })
    }
    if (server && mine) {
      barActions.push({ id: 'export', label: t('export.action'), icon: 'export', onSelect: () => void navigate('/export', { state: { assetIds: [...own] } }) })
    }
    if (mine) {
      barActions.push({
        id: 'trash',
        label: server ? t('trash.move') : t('action.remove'),
        icon: 'trash',
        danger: true,
        onSelect: () => photoActions.moveToTrash(own, clear),
      })
    }
  }

  // The keys of the grid and the list that act on photos (04 section 9): on the selection, else on the focused one.
  const [focusRequest, setFocusRequest] = useState<{ id: string } | null>(null)
  const [infoFor, setInfoFor] = useState<string | null>(null)
  const focusedId = () => document.activeElement?.closest('[role="grid"] [data-id]')?.getAttribute('data-id') ?? null
  /** The photos a key acts on, under the same rules as the selection bar's buttons. */
  const targets = () => {
    const focused = focusedId()
    const ids = selected.length ? selected : focused ? [focused] : []
    if (!ids.length) return null
    const own = actOn(ids)
    return { ids: album === null ? own : ids, mine: owned && own.length > 0, done: selected.length ? clear : undefined }
  }
  /** Focus goes to the first item on or past the day, going the way the list is ordered. */
  const jump = (day: number) => {
    const count = snapshot.count
    if (!count) return
    const down = snapshot.keys[0]! >= snapshot.keys[count - 1]!
    let at = 0
    while (at < count - 1 && (down ? dayOf(snapshot.keys[at]!) > day : dayOf(snapshot.keys[at]!) < day)) at++
    setFocusRequest({ id: snapshot.idAt(at) })
  }
  const views = !albumList && timelineOn && !ranked
  useShortcuts(
    {
      favorite: () => {
        const target = targets()
        if (!target?.mine) return false
        void photoActions.favorite(target.ids)
      },
      addToAlbum: () => {
        const target = targets()
        if (!target?.ids.length || !editAlbums) return false
        photoActions.addToAlbum(target.ids, target.done)
      },
      trash: () => {
        const target = targets()
        if (!target?.mine) return false
        photoActions.removeByKey(target.ids, target.done)
      },
      info: () => {
        const id = focusedId()
        if (!id) return false
        setInfoFor(id)
        viewer.open(id)
      },
      setLocation: () => {
        const target = targets()
        if (!target?.mine || !store.canEditDates) return false
        photoActions.setLocation(target.ids, target.done)
      },
      removeChip: (e) => {
        const input = e.target
        if (!(input instanceof HTMLInputElement) || !input.closest('.topbar') || input.value) return false
        const chip = chipsOf(filterState).at(-1)
        if (!chip) return false
        setFilters(chip.remove(filterState))
      },
      ...(views && {
        viewTimeline: () => setViewMode('timeline'),
        viewList: () => setViewMode('list'),
        viewBento: () => setViewMode('bento'),
      }),
      ...(views && dateSort && { jumpDate: () => setDialog('jump') }),
      ...(views && dateSort && viewMode === 'timeline' && { groupDay: () => setMode('day'), groupMonth: () => setMode('month'), groupYear: () => setMode('year') }),
    },
    !active && dialog === null,
  )

  /** Favorites a tile whose row may not be loaded yet (the store needs its revision). */
  const toggleFavorite = (id: string) => {
    if (store.photo(id)) return store.toggleFavorite(id)
    void store.loadPhotos([id]).then(() => store.toggleFavorite(id))
  }

  const groupSwitch = dateSort && (
    <SegmentedControl<GroupMode>
      aria-label={t('timeline.group')}
      value={mode}
      onChange={setMode}
      options={[
        { value: 'day', label: t('timeline.mode.day') },
        { value: 'month', label: t('timeline.mode.month') },
        { value: 'year', label: t('timeline.mode.year') },
      ]}
    />
  )

  // The map of the same photos: the library's or the album's own route, with the filters (there is none of Favorites).
  const showMap =
    // It does not know people and tags either.
    view === 'favorites' || ranked || personId !== null || filterState.personIds.length > 0 || filterState.tagIds.length > 0
      ? undefined
      : () => {
          const pathname = album === null ? '/map' : `${view === 'shared' ? '/shared' : '/albums'}/${encodeURIComponent(album)}/map`
          void navigate({ pathname, search: writeFilters(new URLSearchParams(), placeId === null ? filterState : { ...filterState, places: [placeId] }).toString() })
        }
  const sharedAlbum = view === 'shared' || (albumInfo?.sharedWith ?? 0) > 0
  const listConfig: ListConfig = {
    prefs: listPrefs,
    onPrefs: setListPrefs,
    sort,
    onSort: (next) => setFilters((s) => ({ ...s, sort: next })),
    onFilterCamera: (model) => setFilters((s) => (s.models.includes(model) ? s : { ...s, models: [...s.models, model] })),
    shared: sharedAlbum,
  }
  const columnItems: MenuItem[] = [
    ...DATA_COLUMNS.filter((c) => c !== 'addedBy' || sharedAlbum).map((column) => ({
      id: column,
      label: t(`list.column.${column}`),
      checked: !listPrefs.hidden.includes(column),
      multiple: true,
      onSelect: () =>
        setListPrefs((p) => ({
          ...p,
          hidden: p.hidden.includes(column) ? p.hidden.filter((c) => c !== column) : [...p.hidden, column],
        })),
    })),
    {
      id: 'compact',
      label: t('list.compact'),
      checked: listPrefs.compact,
      multiple: true,
      onSelect: () => setListPrefs((p) => ({ ...p, compact: !p.compact })),
    },
  ]
  const toolbar =
    viewMode === 'list' ? <Menu label={t('list.columns')} align="end" items={columnItems} /> : viewMode === 'timeline' && groupSwitch

  const activeForeign = timelineOn && activeIndex >= 0 && snapshot.isForeign(activeIndex)

  let body: ReactNode = null
  const emptyLibrary = () => <EmptyState query={query} onClearSearch={actions.onClearSearch} onAddPhotos={actions.onAddPhotos} storage={storage} />
  /** The empty library says itself that there is no bucket: the notice above would repeat it, so it waits to know. */
  let saysStorage = false
  if (!albumList && timelineOn) {
    const empty = timeline.status === 'ready' && timeline.layout?.count === 0
    if (timeline.status === 'error' && !timeline.layout) {
      body = (
        <LoadFailed message={t('library.loadFailed')} onRetry={timeline.retry} />
      )
    } else if (empty && (looked.pending || (text && !smart && server && ml.status === 'unknown'))) {
      // Also while it is not known yet whether the text can describe a photo here.
      body = <Loading shape="timeline" label={t('search.looking')} />
    } else if (empty && looked.error) {
      body = <LoadFailed message={t('search.failed')} onRetry={looked.again} />
    } else if (empty && like && !canDescribe) {
      body =
        ml.status === 'unknown' ? (
          <Loading shape="timeline" label={t('search.looking')} />
        ) : (
          <div className="empty" role="status">
            <Icon name="similar" />
            <h2>{t('search.like.off')}</h2>
          </div>
        )
    } else if (empty && smart && !smart.changed) {
      body = (
        <div className="empty" role="status">
          <Icon name="smart" />
          <h2>{t('smart.empty.title')}</h2>
          <p>{t('smart.empty.body')}</p>
        </div>
      )
    } else if (empty && filtering && activeFilterCount({ ...filterState, q: '' }) > 0) {
      body = (
        <div className="empty" role="status">
          <Icon name="search" />
          <h2>{t('filters.empty.title')}</h2>
          <p>{t('filters.empty.body')}</p>
          <Button onClick={() => setFilters(clearAll(filterState))}>{t('filters.clearAll')}</Button>
        </div>
      )
    } else if (empty && like) {
      body = (
        <div className="empty" role="status">
          <Icon name="similar" />
          <h2>{t('search.like.none')}</h2>
        </div>
      )
    } else if (empty && ranked) {
      body = (
        <div className="empty" role="status">
          <Icon name="search" />
          <h2>{t('search.nothing.title')}</h2>
          <p>{t('search.nothing.body', { query })}</p>
          <Button onClick={actions.onClearSearch}>{t('action.clearSearch')}</Button>
        </div>
      )
    } else if (empty && album !== null && (editAlbums || (server && !owned)) && !query) {
      body = (
        <div className="empty">
          <Icon name="album" />
          <h2>{t('albums.empty.title')}</h2>
          <p>{addPhotos ? t('albums.empty.body') : t('shared.emptyViewer')}</p>
        </div>
      )
    } else if (empty && place && !query) {
      body = (
        <div className="empty">
          <Icon name={place.person ? 'people' : 'place'} />
          <h2>{place.person ? t('people.none.photos') : t('places.noPhotos.title')}</h2>
          {!place.person && <p>{t('places.noPhotos.body')}</p>}
        </div>
      )
    } else if (empty) {
      body = emptyLibrary()
      saysStorage = !query
    } else {
      // Also while loading: the grid measures its width, which the first layout needs.
      saysStorage = !timeline.layout?.count
      body = (
        <Timeline
          data={looked.found && looked.pending ? { ...timeline, pending: true } : timeline}
          label={title}
          store={store}
          selection={selection}
          selecting={selected.length > 0}
          onOpen={(id) => viewer.open(id)}
          onToggleFavorite={owned ? toggleFavorite : undefined}
          onRetry={owned ? (id) => void store.retry(id) : undefined}
          list={listConfig}
          draggable={(store.canEditAlbums || canReorder) && finePointer()}
          onReorder={canReorder ? (ids, before) => void reorder(ids, before) : undefined}
          uploaded={loader?.keyKind === 'uploaded'}
          groupAction={
            placeDays
              ? ({ key, label, ids }) => {
                  const mineOfDay = actOn(ids())
                  return mineOfDay.length > 0 && (
                    <DayLocation
                      day={isoDay(key)}
                      label={label}
                      count={mineOfDay.length}
                      suggestions={daySuggestions}
                      onApply={(s) => photoActions.placeAt(mineOfDay, s, spotName(s))}
                      onChoose={() => photoActions.setLocation(mineOfDay)}
                    />
                  )
                }
              : undefined
          }
          groups={groups}
          focusRequest={focusRequest}
        />
      )
    }
  } else if (!albumList) {
    if (visible.length) {
      body = (
        <PhotoGrid
          photos={visible}
          label={title}
          selection={selection}
          selecting={selected.length > 0}
          onOpen={(p) => viewer.open(p.id)}
          onToggleFavorite={owned ? (id) => store.toggleFavorite(id) : undefined}
          onRetry={server && owned ? (id) => void store.retry(id) : undefined}
          paging={server ? { hasMore: list.hasMore, onLoadMore: () => store.loadMore(listQuery) } : undefined}
        />
      )
    } else if (list.error) {
      body = (
        <LoadFailed message={t('library.loadFailed')} onRetry={() => store.open(listQuery)} />
      )
    } else if (list.loading) {
      saysStorage = true
      body = (
        <Loading shape="grid" label={t('library.loading')} />
      )
    } else if (album !== null && (editAlbums || (server && !owned)) && !query) {
      body = (
        <div className="empty">
          <Icon name="album" />
          <h2>{t('albums.empty.title')}</h2>
          <p>{addPhotos ? t('albums.empty.body') : t('shared.emptyViewer')}</p>
        </div>
      )
    } else {
      body = emptyLibrary()
      saysStorage = !query
    }
  }

  // An album shared with the user opened by its plain address (the share mail links to /albums/:id), or the other way
  // round: the address that matches what it is, so the navigation shows where the user is.
  if (album !== null && albumInfo && server) {
    if (view === 'albums' && !owned) return <Navigate to={{ pathname: `/shared/${encodeURIComponent(album)}`, search }} replace />
    if (view === 'shared' && owned) return <Navigate to={{ pathname: `/albums/${encodeURIComponent(album)}`, search }} replace />
  }
  if (view === 'shared' && album !== null && !albumInfo && shared.loaded && !shared.loading) {
    return (
      <section className="content">
        <div className="empty" role="status">
          <Icon name="shared" />
          <h2>{t('shared.gone.title')}</h2>
          <p>{t('shared.gone.body')}</p>
          <Link className="btn btn--secondary" to={{ pathname: '/shared', search }}>
            {t('shared.gone.back')}
          </Link>
        </div>
      </section>
    )
  }

  return (
    <section className="content">
      {store.saveError() && <SaveError message={store.saveError()!} />}
      {storage && !saysStorage && view !== 'shared' && <StorageNotice problem={storage} />}
      {banner}
      {place?.header}
      {!place && <div className="section-heading">
        <div>
          {album !== null && (
            <Link className="back-link" to={{ pathname: view === 'shared' ? '/shared' : '/albums', search }}>
              {view === 'shared' ? t('shared.back') : t('library.backToAlbums')}
            </Link>
          )}
          {like && (
            <Link className="back-link" to="/">
              {t('search.like.back')}
            </Link>
          )}
          {smart && (
            <Link className="back-link" to="/albums">
              {t('library.backToAlbums')}
            </Link>
          )}
          <p className="eyebrow">
            {smart ? t('smart.eyebrow') : view === 'shared' && albumInfo?.ownerName ? t('shared.by', { name: albumInfo.ownerName }) : t('library.eyebrow')}
          </p>
          <h1>{title}</h1>
        </div>
        <p>
          {counted ? (albumList ? t('library.albumCount', { count }) : t('library.photoCount', { count })) : counting ? t('status.loading') : '\u00a0'}
        </p>
      </div>}
      {smart?.tools}
      {editAlbums && albumList && (
        <div className="album-tools">
          <Button onClick={() => setDialog('new')}>
            <Icon name="plus" />
            {t('albums.new')}
          </Button>
          {/* On small screens this is the way to People and Tags: the bar at the bottom has no room for more. */}
          {people && (
            <Link className="btn btn--secondary albums-people" to="/people">
              <Icon name="people" />
              {t('nav.people')}
            </Link>
          )}
          {server && (
            <Link className="btn btn--secondary albums-people" to="/tags">
              <Icon name="tag" />
              {t('nav.tags')}
            </Link>
          )}
        </div>
      )}
      {store.canEditAlbums && albumInfo && (
        <div className="album-header">
          <div className="album-tools">
            {addPhotos && albumUploads && <AlbumUploadButton uploads={albumUploads} album={albumInfo} />}
            {addPhotos && (
              <Link className="btn btn--secondary" to={{ pathname: `${albumBase}/${encodeURIComponent(albumInfo.id)}/add`, search }}>
                <Icon name="plus" />
                {t('albums.addPhotos')}
              </Link>
            )}
            {server && albumInfo.count > 0 && (
              <Link className="btn btn--ghost" to={{ pathname: `${albumBase}/${encodeURIComponent(albumInfo.id)}/map`, search: mapSearch }}>
                <Icon name="map" />
                {t('albums.showOnMap')}
              </Link>
            )}
            {albumInfo.count > 0 && (
              <Button variant="ghost" busy={photoActions.busy('download')} busyText={t('download.preparing')} onClick={() => void photoActions.download({ albumId: albumInfo.id })}>
                <Icon name="download" />
                {t('albums.download')}
              </Button>
            )}
            {server && editAlbums && albumInfo.count > 0 && (
              <Link className="btn btn--ghost" to={{ pathname: '/export', search: `?album=${encodeURIComponent(albumInfo.id)}` }}>
                <Icon name="export" />
                {t('export.action')}
              </Link>
            )}
            {editAlbums && (
              <>
                <Button variant="ghost" onClick={() => setDialog('rename')}>
                  {t('albums.rename')}
                </Button>
                <Button variant="ghost" onClick={() => setDialog('delete')}>
                  {t('albums.delete')}
                </Button>
              </>
            )}
            {!owned && (
              <Button variant="ghost" onClick={() => setDialog('leave')}>
                {t('shared.leave')}
              </Button>
            )}
          </div>
          <div className="album-header__share">
            {!owned && store.canShare && <OwnLocationSlot album={albumInfo} />}
            {owned && store.canShare && <AlbumShareSlot album={albumInfo} revision={store.shareRevision(albumInfo.id)} />}
            {!owned && (
              <span className={contributor ? 'badge badge--accent' : 'badge'}>
                {t(`shared.roles.${contributor ? 'contributor' : 'viewer'}`)}
              </span>
            )}
          </div>
        </div>
      )}
      {albumInfo && albumUploads && <AlbumUploadProgress uploads={albumUploads} albumId={albumInfo.id} />}
      {albumList &&
        (albums.length > 0 ? (
          <AlbumRow albums={albums} detailed={server} />
        ) : meta === 'loading' ? (
          <Loading shape="cards" label={t('albums.loading')} />
        ) : meta === 'failed' ? (
          <LoadFailed message={t('albums.loadFailed')} onRetry={() => store.reloadMeta()} />
        ) : (
          <div className="empty">
            <Icon name="album" />
            <h2>{t('albums.none.title')}</h2>
            <p>{server ? t('albums.none.body') : t('albums.none.local')}</p>
          </div>
        ))}
      {albumList && server && <SmartAlbumList albumName={(id) => store.albumName(id)} />}
      {!albumList && timelineOn && (
        <FilterBar
          state={filterState}
          onChange={setFilters}
          albumFacet={album === null && server && (albums.length > 0 || shared.albums.length > 0 || filterState.albums.length > 0)}
          albumSort={album !== null && server}
          facets={facets}
          count={timeline.layout && !timeline.pending && !looked.pending ? snapshot.count : null}
          pending={timeline.pending || looked.pending}
          ranked={ranked}
          onLeaveFavorites={view === 'favorites' ? (next) => void navigate({ pathname: '/', search: writeFilters(new URLSearchParams(), next).toString() }) : undefined}
          hide={place && (place.person ? PERSON_FACETS : PLACE_FACETS)}
          people={people}
          tags={tags}
          uploaders={view === 'shared' || (facets.data?.facets.uploadedBy.length ?? 0) > 1}
          onSave={server && album === null && !place && !ranked && (!smart || smart.changed) ? () => setDialog('smart') : undefined}
          views={
            <>
              {toolbar}
              {!ranked && <ViewSwitcher value={viewMode} onChange={setViewMode} onMap={showMap} mapHint={t('views.noMap')} />}
            </>
          }
        />
      )}
      {ask && timelineOn && (
        // Its line is there from the first letter on, so what it says moves nothing.
        <div className="search-note">
          <Suspense fallback={null}>
            <SearchNote search={looked} like={like ? store.photo(like) : undefined} />
          </Suspense>
        </div>
      )}
      {!albumList && timelineOn && filtering && selection.hidden > 0 && (
        <p className="filter-bar__note">{t('filters.hiddenSelected', { count: selection.hidden })}</p>
      )}
      {inAlbumOrder && !canReorder && <p className="filter-bar__note">{t('albums.order.clearFilters')}</p>}
      {inAlbumOrder && <VisuallyHidden role="status">{moveSaid}</VisuallyHidden>}
      {placeDays && snapshot.count > 0 && <p className="filter-bar__note">{t('locations.day.hint')}</p>}
      {!albumList && timelineOn && processing && (
        <p className="processing-line">
          <span className="spinner" aria-hidden="true" />
          <span id="processing-text">
            {processing.done > 0 ? t('library.processingSome', processing) : t('library.processingAll', { total: processing.total })}
          </span>
          {processing.done > 0 && <progress aria-labelledby="processing-text" value={processing.done} max={processing.total} />}
        </p>
      )}
      {!albumList && <SelectionBar count={selected.length} actions={barActions} onClear={clear} />}
      {leftOut > 0 && (
        <p className="filter-bar__note" role="status">
          {own.length > 0 ? t('selection.someForeign', { others: leftOut, own: own.length }) : t('selection.allForeign')}
        </p>
      )}
      {body}
      {photoActions.dialogs}
      <SelectAllConfirm selection={selection} />
      {dialog === 'jump' && <JumpToDate onJump={jump} onClose={() => setDialog(null)} />}
      {dialog === 'move' && canReorder && selected.length > 0 && (
        <MoveDialog count={selected.length} onMove={moveStep} onClose={() => setDialog(null)} />
      )}
      {dialog === 'smart' && (
        <SaveSmartAlbum
          onClose={() => setDialog(null)}
          onSave={async (name) => {
            void navigate(smartAlbumLink(await createSmartAlbum({ name, filter: toSaved(filterState, view === 'favorites'), sort })))
          }}
        />
      )}
      {dialog === 'new' && (
        <NewAlbum
          onClose={() => setDialog(null)}
          onCreate={async (name) => {
            const created = await store.addToAlbum({ name }, [])
            void navigate({ pathname: `/albums/${encodeURIComponent(created.id)}`, search })
          }}
        />
      )}
      {dialog === 'rename' && albumInfo && (
        <RenameAlbum album={albumInfo} onClose={() => setDialog(null)} onRename={(name) => store.renameAlbum(albumInfo.id, name)} />
      )}
      {dialog === 'leave' && albumInfo && (
        <LeaveAlbum
          album={albumInfo}
          onClose={() => setDialog(null)}
          onLeave={async () => {
            await store.leaveAlbum(albumInfo.id)
            setToast(t('shared.left', { name: albumInfo.name }))
            void navigate({ pathname: '/shared', search })
          }}
        />
      )}
      {dialog === 'delete' && albumInfo && (
        <DeleteAlbum
          album={albumInfo}
          onClose={() => setDialog(null)}
          onDelete={async () => {
            await store.deleteAlbum(albumInfo.id)
            void navigate({ pathname: '/albums', search })
          }}
        />
      )}
      {server && viewer.openId && !active && (
        <ViewerWait
          state={store.photoState(viewer.openId)}
          onRetry={() => (timelineOn ? void store.loadPhotos([viewer.openId!]) : store.requestPhoto(viewer.openId!))}
          onClose={viewer.close}
        />
      )}
      {active && (
        <Viewer
          photo={active}
          hasPrev={!!prevId}
          hasNext={!!nextId}
          onPrev={() => stepTo(prevId)}
          onNext={() => stepTo(nextId)}
          onFirst={() => total > 0 && stepTo(idAt(0))}
          onLast={() => total > 0 && stepTo(idAt(total - 1))}
          position={activeIndex >= 0 ? { index: activeIndex, total } : undefined}
          showInfo={infoFor === active.id}
          onClose={() => {
            setInfoFor(null)
            viewer.close()
          }}
          onFavorite={owned && !activeForeign ? (id) => store.toggleFavorite(id) : undefined}
          onShare={sharing.share}
          onDownload={(url) => void downloadForeign(url, clickDownload, t, setToast)}
          trash={server}
          onRemove={owned && !activeForeign ? (ids) => photoActions.moveToTrash(ids, () => viewer.openId && viewer.close()) : undefined}
          onRemoveKey={owned && !activeForeign ? (ids) => photoActions.removeByKey(ids, () => viewer.openId && viewer.close()) : undefined}
          onEditDate={owned && !activeForeign && store.canEditDates ? (p) => photoActions.editDate([p.id]) : undefined}
          onSetLocation={owned && !activeForeign && store.canEditDates ? (p) => photoActions.setLocation([p.id]) : undefined}
          onAddToAlbum={editAlbums && !activeForeign ? (p) => photoActions.addToAlbum([p.id]) : undefined}
          onFindSimilar={canDescribe && active.id !== like ? (p) => void navigate({ pathname: '/', search: `?like=${encodeURIComponent(p.id)}` }) : undefined}
          onSetCover={editAlbums && album !== null ? (p) => void photoActions.setCover(album, p.id) : undefined}
        />
      )}
      {sharing.dialog}
    </section>
  )
}
