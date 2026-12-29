import { createRoot } from 'react-dom/client'
import { useEffect, useEffectEvent, useState, useRef, type ReactNode, type CSSProperties } from 'react'
import {
  AudioLines,
  ListMusic,
  Plus,
  Inbox,
  Library,
  Disc3,
  Search,
  UsersRound,
  Settings,
  X,
  Check,
  ChevronLeft,
  ChevronRight,
  Ellipsis,
  Menu,
  Clock3,
  ArrowDownWideNarrow,
  SlidersHorizontal,
  LayoutGrid,
  List,
  ListChecks,
  Headphones,
  Link2,
  Upload,
  ArrowUpRight,
  UserPlus,
  RotateCcw,
  Trash2,
  Copy,
  Music2,
  LogOut,
  Languages,
  ShieldCheck,
  Pencil,
  ChevronDown,
  Bell,
} from 'lucide-react'
import '@fontsource-variable/inter/index.css'
import './style.css'
import {
  request,
  SignedOut,
  demo,
  formatTime,
  type State,
  type Track,
  type Body,
  type Result,
  type Submission,
} from './api'
import hero from './afterimage.webp'
import covers from './covers.webp'

type Translate = (english: string, chinese: string) => string
type Modal =
  | 'add'
  | 'new'
  | 'rename'
  | 'track'
  | 'settings'
  | 'devices'
  | 'members'
  | 'review'
  | 'rematch'
  | 'confirm'
  | 'secret'
  | 'follow'
  | 'filters'
  | 'playlist'
type Page = 'inbox' | 'library' | 'catalog' | 'artists' | 'review' | 'activity' | number
function Logo() {
  return (
    <div className="brand">
      <svg viewBox="0 0 40 40" aria-hidden>
        <path
          d="M3 17v6m8.5-14v22M20 3v34m8.5-27v20M37 16v8"
          stroke="currentColor"
          strokeWidth="5.6"
          strokeLinecap="round"
        />
      </svg>
      JAMS
    </div>
  )
}
function art(track?: Track): CSSProperties {
  if (import.meta.env.MODE === 'demo' && track?.art !== undefined)
    return {
      backgroundImage: 'url(' + covers + ')',
      backgroundSize: '400% 400%',
      backgroundPosition:
        ((track.art % 4) * 100) / 3 + '% ' + (Math.floor(track.art / 4) * 100) / 3 + '%',
    }
  if (track?.has_cover) return { backgroundImage: 'url(/api/tracks/' + track.id + '/cover)' }
  return {}
}
function Cover({ track }: { track?: Track }) {
  return (
    <span className="cover" style={art(track)}>
      {!track?.has_cover && <Music2 />}
    </span>
  )
}
function Dialog({
  children,
  onClose,
  title,
}: {
  children: ReactNode
  onClose: () => void
  title: string
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    ref.current?.showModal()
  }, [])
  return (
    <dialog
      aria-label={title}
      ref={ref}
      onCancel={onClose}
      onClick={(e) => {
        if (e.target === ref.current) onClose()
      }}
    >
      <div className="dialog-body">
        <div className="line">
          <h2>{title}</h2>
          <button aria-label="Close" className="icon" onClick={onClose}>
            <X />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  )
}
function Login({ t, submit }: { t: Translate; submit: (path: string, body: Body) => void }) {
  const [invite, setInvite] = useState(new URLSearchParams(location.hash.slice(1)).get('invite'))
  return (
    <div className="auth">
      <form
        onSubmit={(e) => {
          e.preventDefault()
          submit(
            invite === null ? 'auth/login' : 'auth/register',
            Object.fromEntries(new FormData(e.currentTarget)),
          )
        }}
      >
        <Logo />
        <h1>{invite === null ? t('Sign in', '登入') : t('Join JAMS', '加入 JAMS')}</h1>
        <label>
          {t('Username', '使用者名稱')}
          <input required name="username" autoComplete="username" />
        </label>
        <label>
          {t('Password', '密碼')}
          <input
            required
            minLength={invite === null ? 1 : 12}
            placeholder={invite === null ? '' : t('At least 12 characters', '至少 12 個字元')}
            type="password"
            name="password"
            autoComplete={invite === null ? 'current-password' : 'new-password'}
          />
        </label>
        {invite !== null && (
          <label>
            {t('Invite code', '邀請碼')}
            <input required name="invite" defaultValue={invite} />
          </label>
        )}
        <button className="primary">
          {invite === null ? t('Sign in', '登入') : t('Create account', '建立帳號')}
        </button>
        <button type="button" onClick={() => setInvite(invite === null ? '' : null)}>
          {invite === null ? t('I have an invite', '我有邀請碼') : t('Back to sign in', '返回登入')}
        </button>
      </form>
    </div>
  )
}
function App() {
  const [zh, setZh] = useState(() => localStorage.getItem('jams.lang') === 'zh')
  const t: Translate = (a, b) => (zh ? b : a)
  const [state, setState] = useState<State | null>()
  const [error, setError] = useState('')
  const [toast, setToast] = useState<{ text: string; undo?: () => void }>()
  const [modal, setModal] = useState<Modal>()
  const [page, setPage] = useState<Page>('inbox')
  const [drawer, setDrawer] = useState(false)
  const [query, setQuery] = useState('')
  const [genre, setGenre] = useState('')
  const [sort, setSort] = useState('new')
  const [grid, setGrid] = useState(false)
  const [slide, setSlide] = useState(0)
  const [track, setTrack] = useState<Track>()
  const [item, setItem] = useState<Submission>()
  const [fileMode, setFileMode] = useState(false)
  const [source, setSource] = useState('')
  const [secret, setSecret] = useState('')
  const [confirm, setConfirm] = useState<{ text: string; run: () => void }>()
  const [busy, setBusy] = useState(false)
  const search = useRef<HTMLInputElement>(null)
  const version = useRef(0)
  const [now, setNow] = useState(Date.now)
  const refresh = useEffectEvent(() => {
    void load()
  })
  function fail(e: unknown) {
    if (e instanceof SignedOut) {
      setState(null)
      setModal(undefined)
    } else setError(e instanceof Error ? e.message : String(e))
  }
  async function load() {
    const v = ++version.current
    try {
      const result = await request('state')
      if (v === version.current) setState(result)
    } catch (e) {
      if (v === version.current) fail(e)
    }
  }
  useEffect(() => {
    queueMicrotask(refresh)
    function shortcut(e: KeyboardEvent) {
      if (e.key === 'Escape') setDrawer(false)
      if (
        (e.key === '/' || ((e.ctrlKey || e.metaKey) && e.key === 'k')) &&
        !document.querySelector('dialog') &&
        !(e.target instanceof HTMLInputElement)
      ) {
        e.preventDefault()
        search.current?.focus()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  useEffect(() => {
    if (!state || demo) return
    const timer = setInterval(() => {
      if (!document.hidden && !busy) refresh()
    }, 45000)
    return () => clearInterval(timer)
  }, [state, busy])
  useEffect(() => {
    document.documentElement.lang = zh ? 'zh-Hant' : 'en'
    localStorage.setItem('jams.lang', zh ? 'zh' : 'en')
  }, [zh])
  useEffect(() => {
    if (toast) {
      const timer = setTimeout(() => setToast(undefined), 4400)
      return () => clearTimeout(timer)
    }
  }, [toast])
  function open(m?: Modal) {
    if (m !== 'secret') setSecret('')
    setNow(Date.now())
    setDrawer(false)
    setError('')
    setModal(m)
  }
  function go(p: Page) {
    setPage(p)
    setQuery('')
    setGenre('')
    setSort('new')
    setSlide(0)
    open()
    window.scrollTo(0, 0)
  }
  function ask(text: string, run: () => void) {
    setConfirm({ text, run })
    open('confirm')
  }
  async function post(path: string, body: Body = {}, message = '', after?: (r: Result) => void) {
    if (busy) return
    setError('')
    setBusy(true)
    setToast(undefined)
    try {
      const result = await request(path, body, state?.csrf)
      if (path === 'auth/logout') {
        version.current++
        setState(null)
        go('inbox')
        return
      }
      if (path.startsWith('auth/')) history.replaceState(null, '', location.pathname)
      await load()
      setModal(undefined)
      if (message) setToast({ text: message })
      after?.(result)
    } catch (e) {
      fail(e)
    } finally {
      setBusy(false)
    }
  }
  const err = error && (
    <button role="alert" className="error" onClick={() => setError('')}>
      {error} <X />
    </button>
  )
  if (!state)
    return (
      <>
        {state === null ? (
          <Login t={t} submit={post} />
        ) : (
          <div className="auth">
            <Logo />
            {error && (
              <button
                onClick={() => {
                  setError('')
                  void load()
                }}
              >
                {t('Retry', '重試')}
              </button>
            )}
          </div>
        )}
        {err}
      </>
    )
  const { user, inbox, playlists, tracks, artists, admin, subscriptions, submissions, app_passwords } =
    state
  const byId = new Map(tracks.map((track) => [track.id, track]))
  const pending = new Set(inbox.filter((r) => r.status === 'pending').map((r) => r.track_id))
  const kept = new Set(inbox.filter((r) => r.status === 'kept').map((r) => r.track_id))
  const statuses: Record<string, string> = {
    pending: t('Pending', '等待處理'),
    review: t('In review', '審核中'),
    'metadata-only': t('Needs audio', '需要音訊'),
    unverified: t('Unverified', '未驗證'),
    approved: t('Approved', '已通過'),
    rejected: t('Rejected', '已拒絕'),
  }
  const reviews = admin?.submissions.filter((s) => s.status === 'review') || []
  const playlist = playlists.find((p) => p.id === page)
  const searching = !!query.trim()
  const view = searching ? 'catalog' : page
  const matches = (...strings: string[]) =>
    strings.join(' ').toLowerCase().includes(query.trim().toLowerCase())
  const chosen = view === 'inbox' ? pending : view === 'library' ? kept : null
  const base = chosen
    ? inbox
        .filter((i) => chosen.has(i.track_id))
        .map((i) => byId.get(i.track_id)!)
        .filter(Boolean)
    : playlist && !searching
      ? playlist.track_ids.map((id) => byId.get(id)!).filter(Boolean)
      : tracks
  const genres = Array.from(new Set(base.map((x) => x.genre).filter(Boolean))).sort()
  const rows = base.filter(
    (x) => matches(x.title, x.artist, x.album, x.genre) && (!genre || x.genre === genre),
  )
  if (sort !== 'new')
    rows.sort((a, b) =>
      sort === 'artist'
        ? a.artist.localeCompare(b.artist)
        : sort === 'title'
          ? a.title.localeCompare(b.title)
          : a.added_at.localeCompare(b.added_at),
    )
  const featured = demo
    ? [...base].sort((a, b) => Number(b.art === 12) - Number(a.art === 12)).slice(0, 4)
    : base.slice(0, 4)
  const spot = featured[slide % featured.length]
  const pages = {
    inbox: t('Preview inbox', '預覽收件匣'),
    library: t('My library', '我的音樂庫'),
    catalog: t('Catalog', '曲目總覽'),
    artists: t('Artists', '藝人'),
    review: t('Review queue', '待審核'),
    activity: t('Submissions', '提交紀錄'),
  }
  const title = searching
    ? t('Search results', '搜尋結果')
    : typeof page === 'number'
      ? playlist?.name
      : pages[page]
  function nav(p: Page, icon: ReactNode, count?: number) {
    return (
      <button
        key={p}
        onClick={() => go(p)}
        className={'nav-link ' + (view === p ? 'active' : '')}
        aria-current={view === p ? 'page' : undefined}
      >
        {icon}
        <span>{typeof p === 'number' ? playlists.find((x) => x.id === p)?.name : pages[p]}</span>
        {!!count && <b>{count}</b>}
      </button>
    )
  }
  function mark(x: Track, status: string) {
    const previous = pending.has(x.id) ? 'pending' : kept.has(x.id) ? 'kept' : 'dismissed'
    void post('inbox/' + x.id, { status }, '', () =>
      setToast({
        text:
          status === 'kept' ? t('Kept in your library', '已加入音樂庫') : t('Track dismissed', '已略過'),
        undo: () => void post('inbox/' + x.id, { status: previous }),
      }),
    )
  }
  function subscribe(id: number) {
    const on = subscriptions.includes(id)
    return (
      <button
        className="outline"
        onClick={() =>
          post(
            'artists/' + id + '/subscription',
            { subscribed: !on },
            on ? t('Unfollowed', '已取消追蹤') : t('Following artist', '已追蹤藝人'),
          )
        }
      >
        {on ? <Check /> : <Plus />}
        {on ? t('Following', '追蹤中') : t('Follow', '追蹤')}
      </button>
    )
  }
  function details(x: Track, m: Modal = 'track') {
    setTrack(x)
    open(m)
  }
  function add(url = '') {
    setSource(url)
    setFileMode(!!url)
    open('add')
  }
  function keepButton(x: Track) {
    return (
      <button
        className="keep"
        aria-label={t('Keep ', '保留 ') + x.title}
        onClick={() => mark(x, 'kept')}
      >
        <Plus />
        {t('Keep', '保留')}
      </button>
    )
  }
  function dismiss(x: Track) {
    return (
      <button
        className="icon dismiss"
        aria-label={t('Dismiss ', '略過 ') + x.title}
        title={t('Dismiss', '略過')}
        onClick={() => mark(x, 'dismissed')}
      >
        <X />
      </button>
    )
  }
  function listItem(x: Track, i: number) {
    return (
      <div className="song" key={x.id + '-' + i}>
        <button className="track" onClick={() => details(x)}>
          <Cover track={x} />
          <span>
            <strong>{x.title}</strong>
            <small>{x.artist}</small>
          </span>
        </button>
        <span className="album">{x.album || '—'}</span>
        <span className="genre">{x.genre || '—'}</span>
        <span className="duration">{formatTime(x.duration)}</span>
        <div className="actions">
          {view === 'inbox' && dismiss(x)}
          {!kept.has(x.id) ? (
            keepButton(x)
          ) : (
            <button
              className="icon"
              title={t('Add to playlist', '加入播放清單')}
              onClick={() => details(x, 'playlist')}
            >
              <ListMusic />
            </button>
          )}
          <button
            className="icon"
            aria-label={t('Options for ', '選項 ') + x.title}
            onClick={() => details(x)}
          >
            <Ellipsis />
          </button>
        </div>
      </div>
    )
  }
  function addPlaylist(p: { id: number; track_ids: number[] }, x: Track) {
    const exists = p.track_ids.includes(x.id)
    return post(
      'playlists/' + p.id,
      { track_ids: exists ? p.track_ids.filter((id) => id !== x.id) : [...p.track_ids, x.id] },
      exists ? t('Removed from playlist', '已從播放清單移除') : t('Added to playlist', '已加入播放清單'),
    )
  }
  const reviewPath = modal === 'rematch' ? 'admin/tracks/' : 'admin/submissions/'
  const labels = {
    add: t('Add music', '新增音樂'),
    new: t('New playlist', '新增播放清單'),
    rename: t('Rename playlist', '重新命名播放清單'),
    track: t('Track details', '曲目資訊'),
    settings: t('Settings', '設定'),
    members: t('Members & invites', '成員與邀請'),
    devices: t('Connect a player', '連接播放器'),
    rematch: t('Review catalog match', '重新配對曲目'),
    review: t('Review submission', '審核曲目'),
    confirm: t('Confirm action', '確認操作'),
    secret: t('Copy and save', '複製並儲存'),
    follow: t('Follow an artist', '追蹤藝人'),
    filters: t('Filter tracks', '篩選曲目'),
    playlist: t('Add to playlist', '加入播放清單'),
  }
  return (
    <div className={'shell ' + (busy ? 'busy' : '')}>
      {drawer && <div className="shade" onClick={() => setDrawer(false)} />}
      <aside className={drawer ? 'show' : ''}>
        <Logo />
        <nav>
          {nav('inbox', <Inbox />, pending.size)}
          {nav('library', <Library />)}
          {nav('artists', <UsersRound />)}
          {nav('catalog', <Disc3 />)}
          <div className="section">
            {t('Playlists', '播放清單')}
            <button
              aria-label={labels.new}
              className="icon"
              onClick={() => {
                setTrack(undefined)
                open('new')
              }}
            >
              <Plus />
            </button>
          </div>
          {playlists.map((p) => nav(p.id, <Cover track={byId.get(p.track_ids[0])} />))}
          {admin && (
            <>
              <div className="section">{t('Admin', '管理')}</div>
              {nav('review', <ListChecks />, reviews.length)}
            </>
          )}
        </nav>
        <div className="foot">
          <button className="nav-link" onClick={() => open('devices')}>
            <Headphones />
            {labels.devices}
          </button>
          <button className="nav-link" onClick={() => open('settings')}>
            <Settings />
            {labels.settings}
          </button>
          {demo && (
            <button className="demo" onClick={() => open('settings')}>
              <i />
              {t('Demo mode', '展示模式')}
            </button>
          )}
        </div>
      </aside>
      <main>
        <header>
          <button className="icon mobile" aria-label={t('Menu', '選單')} onClick={() => setDrawer(true)}>
            <Menu />
          </button>
          <div className="search">
            <Search />
            <input
              type="search"
              aria-label={t('Search catalog', '搜尋曲目')}
              ref={search}
              value={query}
              placeholder={t('Search tracks, artists, albums…', '搜尋歌曲、藝人、專輯…')}
              onChange={(e) => {
                setQuery(e.target.value)
                setGenre('')
              }}
            />
            {!query && <kbd>/</kbd>}
          </div>
          <button className="primary add" onClick={() => add()} aria-label={labels.add}>
            <Plus />
            <span>{labels.add}</span>
          </button>
          <button
            className={'icon activity ' + (view === 'activity' ? 'on' : '')}
            aria-label={pages.activity}
            title={pages.activity}
            onClick={() => go('activity')}
          >
            <Bell />
            {submissions.some((s) => s.status === 'metadata-only') && <i />}
          </button>
          <button className="avatar" aria-label={user.username} onClick={() => open('settings')}>
            {user.username.slice(0, 2).toUpperCase()}
          </button>
        </header>
        {view === 'inbox' && spot && (
          <section className="hero">
            <div
              className="backdrop"
              key={spot.id}
              style={
                import.meta.env.MODE === 'demo' && spot.art === 12
                  ? { backgroundImage: 'url(' + hero + ')' }
                  : art(spot)
              }
            />
            <div className="feature">
              <div className="kicker">
                <AudioLines />
                {t('Release spotlight', '精選發行')}
              </div>
              <h1>
                <button onClick={() => details(spot)}>{spot.title}</button>
              </h1>
              <p>
                {spot.artist}
                <i />
                {spot.genre || spot.album || t('Single', '單曲')}
                <i />
                {formatTime(spot.duration)}
              </p>
              <div className="hero-buttons">
                {keepButton(spot)}
                {dismiss(spot)}
              </div>
            </div>
            {featured.length > 1 && (
              <>
                <div className="dots">
                  {featured.map((x, i) => (
                    <button
                      key={x.id}
                      aria-label={x.title}
                      className={spot === x ? 'selected' : ''}
                      onClick={() => setSlide(i)}
                    />
                  ))}
                </div>
                <div className="arrows">
                  <button
                    className="icon"
                    aria-label={t('Previous release', '上一首')}
                    onClick={() => setSlide((slide + featured.length - 1) % featured.length)}
                  >
                    <ChevronLeft />
                  </button>
                  <button
                    className="icon"
                    aria-label={t('Next release', '下一首')}
                    onClick={() => setSlide((slide + 1) % featured.length)}
                  >
                    <ChevronRight />
                  </button>
                </div>
              </>
            )}
          </section>
        )}
        <div className="heading">
          <h2>{title}</h2>
          {view === 'artists' ? (
            <button className="outline" onClick={() => open('follow')}>
              <UserPlus />
              {labels.follow}
            </button>
          ) : view === 'review' || view === 'activity' ? (
            <button className="icon" aria-label={t('Refresh', '重新整理')} onClick={load}>
              <RotateCcw />
            </button>
          ) : (
            <>
              <span className="count">{rows.length}</span>
              <div className="tools">
                {playlist && !searching && (
                  <>
                    <button className="icon" aria-label={labels.rename} onClick={() => open('rename')}>
                      <Pencil />
                    </button>
                    <button
                      className="icon"
                      aria-label={t('Delete playlist', '刪除播放清單')}
                      onClick={() =>
                        ask(t('Delete this playlist?', '刪除此播放清單？'), () =>
                          post('playlists/' + page + '/delete', {}, '', () => go('library')),
                        )
                      }
                    >
                      <Trash2 />
                    </button>
                  </>
                )}
                <button
                  className={'tool ' + (genre ? 'on' : '')}
                  onClick={() => open('filters')}
                  aria-label={labels.filters}
                >
                  <SlidersHorizontal />
                  <span>{genre || t('Filter', '篩選')}</span>
                </button>
                <label className="tool order">
                  <ArrowDownWideNarrow />
                  <span>
                    {
                      [
                        t('Newest', '最新'),
                        t('Oldest', '最早'),
                        t('Title', '曲名'),
                        t('Artist', '藝人'),
                      ][['new', 'old', 'title', 'artist'].indexOf(sort)]
                    }
                  </span>
                  <ChevronDown />
                  <select
                    aria-label={t('Sort by', '排序方式')}
                    value={sort}
                    onChange={(e) => setSort(e.target.value)}
                  >
                    <option value="new">{t('Newest', '最新')}</option>
                    <option value="old">{t('Oldest', '最早')}</option>
                    <option value="title">{t('Title', '曲名')}</option>
                    <option value="artist">{t('Artist', '藝人')}</option>
                  </select>
                </label>
                <div className="switch">
                  <button
                    aria-label={t('List view', '列表')}
                    className={!grid ? 'picked' : ''}
                    onClick={() => setGrid(false)}
                  >
                    <List />
                  </button>
                  <button
                    aria-label={t('Grid view', '格狀')}
                    className={grid ? 'picked' : ''}
                    onClick={() => setGrid(true)}
                  >
                    <LayoutGrid />
                  </button>
                </div>
              </div>
            </>
          )}
        </div>
        {view === 'artists' ? (
          <div className="artists">
            {artists.length === 0 && (
              <p>{t('Follow an artist to start your inbox.', '追蹤藝人以接收新音樂。')}</p>
            )}
            {artists.map((a) => (
              <div className="line entry" key={a.id}>
                <button
                  className="track"
                  onClick={() => {
                    go('catalog')
                    setQuery(a.name)
                  }}
                >
                  <Cover track={tracks.find((x) => x.artist_id === a.id)} />
                  <strong>{a.name}</strong>
                </button>
                {subscribe(a.id)}
              </div>
            ))}
          </div>
        ) : view === 'review' || view === 'activity' ? (
          <>
            {!(view === 'review' ? reviews : submissions).length && (
              <p className="empty">{t('Nothing waiting here.', '目前沒有項目。')}</p>
            )}
            {(view === 'review' ? reviews : submissions).map((s) => (
              <div className="line entry" key={s.id}>
                <div>
                  <strong>{s.title || s.url}</strong>
                  <small>
                    {s.artist} {s.username} · {statuses[s.status] || s.status}
                  </small>
                  <small>{s.notes}</small>
                  {s.url?.startsWith('https://') && (
                    <a className="source-link" href={s.url} target="_blank" rel="noopener noreferrer">
                      {t('View source', '檢視來源')} ↗
                    </a>
                  )}
                </div>
                {s.status === 'review' && admin && (
                  <button
                    className="outline"
                    onClick={() => {
                      setItem(s)
                      open('review')
                    }}
                  >
                    {t('Review', '審核')}
                  </button>
                )}
                {s.status === 'metadata-only' && !s.url?.includes('/album/') && (
                  <button className="outline" onClick={() => add(s.url)}>
                    <Upload />
                    {t('Add file', '新增檔案')}
                  </button>
                )}
              </div>
            ))}
          </>
        ) : rows.length ? (
          <div className={grid ? 'grid' : 'table'}>
            {!grid && (
              <div className="columns">
                <span>{t('Track', '曲目')}</span>
                <span className="album">{t('Album', '專輯')}</span>
                <span className="genre">{t('Genre', '曲風')}</span>
                <span className="duration">
                  <Clock3 />
                </span>
                <span />
              </div>
            )}
            {rows.map(listItem)}
          </div>
        ) : (
          <div className="empty">
            <Disc3 />
            <h3>
              {searching || genre
                ? t('No matching tracks', '沒有相符的曲目')
                : t('No tracks here yet', '尚無曲目')}
            </h3>
            <button
              className="outline"
              onClick={() =>
                searching || genre ? go(page) : view === 'catalog' ? add() : go('catalog')
              }
            >
              {searching || genre
                ? t('Clear filters', '清除篩選')
                : view === 'catalog'
                  ? labels.add
                  : t('Browse catalog', '瀏覽曲目')}
            </button>
          </div>
        )}
      </main>
      {modal && (
        <Dialog key={modal} title={labels[modal]} onClose={() => open()}>
          {modal === 'settings' && (
            <>
              <p>
                {user.username} · {user.is_admin ? t('Administrator', '管理員') : t('Member', '成員')}
              </p>
              <button className="option" onClick={() => setZh(!zh)}>
                <Languages />
                {zh ? 'English' : '繁體中文'}
              </button>
              <button className="option" onClick={() => open('devices')}>
                <Headphones />
                {labels.devices}
              </button>
              {admin && (
                <button className="option" onClick={() => open('members')}>
                  <UsersRound />
                  {labels.members}
                </button>
              )}
              <button className="option" onClick={() => go('activity')}>
                <Bell />
                {pages.activity}
              </button>
              {demo ? (
                <>
                  <p>
                    {t(
                      'Demo changes stay in this browser. Accounts, imports and player connections are simulated.',
                      '展示資料只保存在此瀏覽器。帳號、匯入和播放器連線皆為模擬。',
                    )}
                  </p>
                  <button
                    className="option danger"
                    onClick={() =>
                      ask(t('Reset all changes in this demo?', '重設所有展示資料？'), () =>
                        post('reset', {}, '', () => go('inbox')),
                      )
                    }
                  >
                    <RotateCcw />
                    {t('Reset demo', '重設展示資料')}
                  </button>
                </>
              ) : (
                <button className="option" onClick={() => post('auth/logout')}>
                  <LogOut />
                  {t('Sign out', '登出')}
                </button>
              )}
            </>
          )}
          {modal === 'devices' && (
            <>
              <p>
                {demo
                  ? t(
                      'This demo simulates device setup. No audio or live credentials are provided.',
                      '此展示模擬裝置設定，沒有音訊或真實憑證。',
                    )
                  : t(
                      'Connect Amperfy or Symfonium using Subsonic. Star a track in Preview Inbox to keep it.',
                      '使用 Subsonic 連接 Amperfy 或 Symfonium。將預覽收件匣的曲目加星即可保留。',
                    )}
              </p>
              <code>
                {demo ? 'https://jams.example' : location.origin}
                <br />
                {user.username}
              </code>
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  void post(
                    'app-passwords',
                    Object.fromEntries(new FormData(e.currentTarget)),
                    '',
                    (r) => {
                      setSecret(r.password!)
                      open('secret')
                    },
                  )
                }}
              >
                <label>
                  {t('Device name', '裝置名稱')}
                  <input name="name" placeholder="Amperfy" required maxLength={50} />
                </label>
                <button className="primary">{t('Create app password', '建立應用程式密碼')}</button>
              </form>
              {app_passwords.map((p) => (
                <div className="line" key={p.id}>
                  {p.name}
                  <button
                    className="outline"
                    onClick={() =>
                      ask(t('Revoke this password?', '撤銷密碼？'), () =>
                        post('app-passwords/' + p.id + '/revoke'),
                      )
                    }
                  >
                    {t('Revoke', '撤銷')}
                  </button>
                </div>
              ))}
            </>
          )}
          {modal === 'members' && admin && (
            <>
              {demo && <p>{t('Demo invites cannot grant access.', '展示邀請無法授予存取權。')}</p>}
              <button
                className="primary"
                onClick={() =>
                  post('admin/invites', {}, '', (r) => {
                    setSecret(demo ? r.token! : location.origin + '/#invite=' + r.token)
                    open('secret')
                  })
                }
              >
                <UserPlus />
                {t('Create invite link', '建立邀請連結')}
              </button>
              {admin.invites
                .filter((i) => !i.used_at && !i.revoked_at && Date.parse(i.expires_at) > now)
                .map((i) => (
                  <div className="line" key={i.id}>
                    {t('Invite', '邀請')} #{i.id} · {new Date(i.expires_at).toLocaleDateString()}
                    <button
                      className="outline"
                      onClick={() => post('admin/invites/' + i.id + '/revoke')}
                    >
                      {t('Revoke', '撤銷')}
                    </button>
                  </div>
                ))}
              {admin.users
                .filter((u) => !u.revoked_at)
                .map((u) => (
                  <div className="line" key={u.id}>
                    {u.username}
                    {u.is_admin ? (
                      <ShieldCheck />
                    ) : (
                      <button
                        className="outline"
                        onClick={() =>
                          ask(t('Revoke this member’s access?', '撤銷成員權限？'), () =>
                            post('admin/users/' + u.id + '/revoke'),
                          )
                        }
                      >
                        {t('Revoke', '撤銷')}
                      </button>
                    )}
                  </div>
                ))}
            </>
          )}
          {modal === 'secret' && (
            <>
              <p>{t('This value is shown only once.', '此內容只會顯示一次。')}</p>
              <code>{secret}</code>
              <button
                className="primary"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(secret)
                    open()
                    setToast({ text: t('Copied', '已複製') })
                  } catch {
                    setError(t('Select the text to copy it manually.', '請選取並複製文字。'))
                  }
                }}
              >
                <Copy />
                {t('Copy', '複製')}
              </button>
            </>
          )}
          {modal === 'confirm' && confirm && (
            <>
              <p>{confirm.text}</p>
              <button className="primary" onClick={confirm.run}>
                {t('Confirm', '確認')}
              </button>
            </>
          )}
          {modal === 'filters' && (
            <>
              <button
                className="option"
                onClick={() => {
                  setGenre('')
                  open()
                }}
              >
                {t('All genres', '所有曲風')}
                {!genre && <Check />}
              </button>
              {genres.map((g) => (
                <button
                  className="option"
                  key={g}
                  onClick={() => {
                    setGenre(g)
                    open()
                  }}
                >
                  {g}
                  {genre === g && <Check />}
                </button>
              ))}
            </>
          )}
          {modal === 'track' && track && (
            <>
              <div className="track summary">
                <Cover track={track} />
                <span>
                  <strong>{track.title}</strong>
                  <small>
                    {track.artist} · {formatTime(track.duration)}
                  </small>
                  <small>
                    {[track.album, track.genre, track.release_date].filter(Boolean).join(' · ')}
                  </small>
                </span>
              </div>
              <small>
                {track.verified
                  ? t('Verified recording', '已驗證錄音')
                  : t('Unverified source tags', '未驗證的來源標籤')}
              </small>
              <div className="line">
                {!kept.has(track.id) && keepButton(track)}
                {track.artist_id && subscribe(track.artist_id)}
              </div>
              <button className="option" onClick={() => open('playlist')}>
                <ListMusic />
                {labels.playlist}
              </button>
              {track.source_url?.startsWith('https://') && (
                <a href={track.source_url} target="_blank" rel="noopener noreferrer" className="option">
                  <ArrowUpRight />
                  {t('View source', '檢視來源')}
                </a>
              )}
              {kept.has(track.id) && (
                <button className="option" onClick={() => mark(track, 'dismissed')}>
                  <X />
                  {t('Remove from library', '從音樂庫移除')}
                </button>
              )}
              {admin && (
                <button
                  className="option"
                  onClick={() =>
                    post('admin/tracks/' + track.id + '/candidates', {}, '', (r) => {
                      setItem({
                        id: track.id,
                        url: track.source_url || '',
                        title: track.title,
                        artist: track.artist,
                        album: track.album || '',
                        status: 'review',
                        notes: '',
                        candidates: r.candidates || [],
                      })
                      open('rematch')
                    })
                  }
                >
                  <RotateCcw />
                  {busy ? t('Looking up matches…', '搜尋中…') : labels.rematch}
                </button>
              )}
              {admin && (
                <button
                  className="option danger"
                  onClick={() =>
                    ask(t('Delete this track for everyone?', '從所有人的曲庫刪除此曲？'), () =>
                      post('admin/tracks/' + track.id + '/delete'),
                    )
                  }
                >
                  <Trash2 />
                  {t('Delete from catalog', '從曲目總覽刪除')}
                </button>
              )}
            </>
          )}
          {modal === 'playlist' && track && (
            <>
              <p>
                {track.title} · {track.artist}
              </p>
              {playlists.map((p) => (
                <button key={p.id} className="option" onClick={() => addPlaylist(p, track)}>
                  {p.track_ids.includes(track.id) ? <Check /> : <Plus />}
                  {p.name}
                </button>
              ))}
              <button className="outline" onClick={() => open('new')}>
                <Plus />
                {labels.new}
              </button>
            </>
          )}
          {(modal === 'rename' || modal === 'new') && (
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void post(
                  modal === 'rename' ? 'playlists/' + page : 'playlists',
                  Object.fromEntries(new FormData(e.currentTarget)),
                  '',
                  (r) => {
                    if (modal === 'new' && r.id) {
                      if (track) void addPlaylist({ id: r.id, track_ids: [] }, track)
                      else go(r.id)
                    }
                  },
                )
              }}
            >
              <label>
                {t('Playlist name', '清單名稱')}
                <input
                  required
                  name="name"
                  maxLength={80}
                  defaultValue={modal === 'rename' ? playlist?.name : ''}
                />
              </label>
              <button className="primary">
                {modal === 'new' ? t('Create playlist', '建立播放清單') : t('Save', '儲存')}
              </button>
            </form>
          )}
          {(modal === 'add' || modal === 'follow') && (
            <>
              {modal === 'add' && (
                <div className="line tabs">
                  <button
                    className={!fileMode ? 'outline active' : 'outline'}
                    onClick={() => setFileMode(false)}
                  >
                    <Link2 />
                    {t('Paste link', '貼上連結')}
                  </button>
                  <button
                    className={fileMode ? 'outline active' : 'outline'}
                    onClick={() => setFileMode(true)}
                  >
                    <Upload />
                    {t('Upload file', '上傳檔案')}
                  </button>
                </div>
              )}
              {demo && (
                <p>
                  {t(
                    'Demo only. No links are fetched and no files leave your device.',
                    '僅供展示。不會擷取連結或上傳檔案。',
                  )}
                </p>
              )}
              <form
                key={String(fileMode)}
                onSubmit={(e) => {
                  e.preventDefault()
                  const data = new FormData(e.currentTarget)
                  if (modal === 'follow')
                    void post(
                      'artists/follow',
                      Object.fromEntries(data),
                      t('Following artist', '已追蹤藝人'),
                    )
                  else
                    void post(
                      fileMode ? 'submissions/upload' : 'submissions',
                      fileMode ? data : Object.fromEntries(data),
                      t('Submitted', '已提交'),
                      () => go('activity'),
                    )
                }}
              >
                {modal === 'add' && fileMode ? (
                  <>
                    <label>
                      {t('Audio file', '音訊檔案')}
                      <input type="file" name="file" accept="audio/*" required />
                    </label>
                    <label>
                      {t('Source link (optional)', '來源連結（選填）')}
                      <input
                        type="url"
                        name="source_url"
                        defaultValue={source}
                        placeholder="https://…"
                      />
                    </label>
                    <label className="checkbox">
                      <input type="checkbox" name="rights_confirmed" value="true" required />
                      {t('I have permission to share this audio.', '我有權分享此音訊。')}
                    </label>
                  </>
                ) : (
                  <>
                    <p>
                      {modal === 'follow'
                        ? t(
                            'Use a YouTube channel or Bandcamp artist URL.',
                            '使用 YouTube 頻道或 Bandcamp 藝人連結。',
                          )
                        : t(
                            'Find a YouTube, YouTube Music or Bandcamp release. Unmatched links need an authorized audio file.',
                            '搜尋 YouTube、YouTube Music 或 Bandcamp 發行內容。未配對的連結須提供已授權音訊。',
                          )}
                    </p>
                    <label>
                      {t('Source link', '來源連結')}
                      <input
                        required
                        type="url"
                        name="url"
                        pattern="https://.+"
                        placeholder="https://…"
                      />
                    </label>
                  </>
                )}
                <button className="primary">
                  {modal === 'follow' ? t('Follow', '追蹤') : t('Submit', '提交')}
                </button>
              </form>
            </>
          )}
          {(modal === 'review' || modal === 'rematch') && item && (
            <>
              <p>
                {item.title} · {item.artist} {item.notes}
              </p>
              {modal === 'rematch' && !item.candidates.length && (
                <small>
                  {t(
                    'No matches found. You can correct the tags and save them as unverified.',
                    '找不到配對。您可更正標籤並以未驗證身分儲存。',
                  )}
                </small>
              )}
              {item.candidates.map((c) => (
                <button
                  key={c.id}
                  className="option"
                  onClick={() =>
                    post(reviewPath + item.id + '/review', {
                      action: 'approve',
                      candidate_id: c.id,
                    })
                  }
                >
                  <Check />
                  {t('Match', '配對')} {c.title} · {c.artist} {c.album}
                </button>
              ))}
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  void post(reviewPath + item.id + '/review', {
                    action: 'unverified',
                    ...Object.fromEntries(new FormData(e.currentTarget)),
                  })
                }}
              >
                <label>
                  {t('Title', '曲名')}
                  <input name="title" required defaultValue={item.title} />
                </label>
                <label>
                  {t('Artist', '藝人')}
                  <input name="artist" required defaultValue={item.artist} />
                </label>
                <label>
                  {t('Album', '專輯')}
                  <input name="album" defaultValue={item.album} />
                </label>
                <button className="primary">{t('Accept as unverified', '以未驗證身分接受')}</button>
              </form>
              {modal === 'review' && (
                <button
                  className="option danger"
                  onClick={() => post(reviewPath + item.id + '/review', { action: 'reject' })}
                >
                  <X />
                  {t('Reject', '拒絕')}
                </button>
              )}
            </>
          )}
          {err}
        </Dialog>
      )}
      {!modal && err}
      {!modal && toast && (
        <div role="status" className="toast">
          <Check />
          {toast.text}
          {toast.undo && <button onClick={toast.undo}>{t('Undo', '復原')}</button>}
        </div>
      )}
    </div>
  )
}
createRoot(document.getElementById('root')!).render(<App />)
