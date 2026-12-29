import type { Body, State, Track, Submission, Result } from './api'

const records = [
  ['Tidal Memory', 'Low Harbor', 'Blue Hour', 'Ambient', 252],
  ['Slow Motion', 'The Satellites', 'Circles', 'Indie Pop', 214],
  ['No Signal', 'Eli Cole', 'No Signal', 'R&B', 186],
  ['Violet Sky', 'Luna Park', 'In Bloom', 'Dream Pop', 278],
  ['Out of Town', 'June Fields', 'Green Room', 'Indie Folk', 225],
  ['Static Birds', 'All At Once', 'In Transit', 'Alternative', 191],
  ['Ultraviolet', 'Ira West', 'Body Double', 'Electronic', 232],
  ['Westbound', 'Daytrip Club', 'California Sun', 'Indie Rock', 201],
  ['Velvet', 'Alma Kei', 'Petal', 'Soul', 192],
  ['Mercury', 'Soft Machine Club', 'Mirror', 'Electronic', 307],
  ['Still Life', 'Luna Park', 'Light Years', 'Dream Pop', 231],
  ['Timberline', 'June Fields', 'High Ground', 'Indie Folk', 262],
  ['Afterimage', 'Mira Vale', 'Afterimage', 'Alternative', 222],
  ['Reprise', 'East Side Trio', 'Session 04', 'Jazz', 302],
  ['Night Bus', 'Low Harbor', 'Interchange', 'Ambient', 179],
  ['Daylight', 'Lio Sun', 'Summer Fruit', 'Indie Pop', 258],
] as const
const key = 'jams.demo.v2'
type DemoStore = Omit<State, 'app_passwords'> & { players: { id: number; name: string }[] }
export function seed(): DemoStore {
  const names = Array.from(new Set<string>(records.map((r) => r[1])))
  const tracks = records.map(([title, artist, album, genre, duration], i): Track => ({
    id: i + 1,
    title,
    artist,
    album,
    genre,
    duration,
    verified: i !== 6,
    artist_id: names.indexOf(artist) + 1,
    added_at: new Date(Date.now() - i * 3600000).toISOString(),
    has_cover: true,
    art: i,
  }))
  const user = { id: 1, username: 'Alex', is_admin: true }
  return {
    user,
    csrf: '',
    artists: names.map((name, i) => ({ name, id: i + 1 })),
    tracks,
    subscriptions: [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11],
    inbox: tracks.map((t) => ({
      track_id: t.id,
      status: t.id <= 11 || t.id === 13 ? 'pending' : 'kept',
      added_at: t.added_at,
    })),
    playlists: [
      { id: 1, name: 'Late Night', track_ids: [15, 12] },
      { id: 2, name: 'Sunday Morning', track_ids: [16, 14] },
      { id: 3, name: 'Deep Focus', track_ids: [12, 15, 14] },
    ],
    players: [],
    submissions: [],
    admin: {
      invites: [],
      users: [user, { id: 2, username: 'Jamie', is_admin: false }],
      submissions: [
        {
          id: 1,
          url: '',
          username: 'Jamie',
          status: 'review',
          title: 'Soft Echo',
          artist: 'Mira Vale',
          album: 'Soft Echo',
          notes: '',
          candidates: [{ id: 'demo-1', title: 'Soft Echo', artist: 'Mira Vale', album: 'Soft Echo' }],
        },
        {
          id: 2,
          url: '',
          username: 'Alex',
          status: 'review',
          title: 'Westbound (Live)',
          artist: 'Daytrip Club',
          album: 'Live Sessions',
          notes: '',
          candidates: [],
        },
      ],
    },
  }
}
export function change(s: DemoStore, path: string, b: Record<string, unknown>): Result {
  const [area, target, action] = path.split('/')
  const id = Number(target),
    admin = s.admin!
  const next = Date.now()
  const now = new Date().toISOString()
  if (b.url) {
    const url = new URL(String(b.url))
    if (
      url.protocol !== 'https:' ||
      !/^((www\.|music\.|m\.)?youtube\.com|youtu\.be|[a-z0-9-]+\.bandcamp\.com)$/.test(url.hostname)
    ) {
      throw Error('Use a YouTube or Bandcamp link.')
    }
  }
  const artistId = (name: string) => {
    let a = s.artists.find((a) => a.name === name)
    if (!a) {
      a = { id: next, name }
      s.artists.push(a)
    }
    return a.id
  }
  if (area === 'inbox') {
    const entry = s.inbox.find((t) => t.track_id === id)
    if (entry) entry.status = String(b.status)
    else s.inbox.push({ track_id: id, status: String(b.status), added_at: now })
  } else if (area === 'artists') {
    const aid =
      target === 'follow'
        ? artistId(
            new URL(String(b.url)).pathname.split('/').filter(Boolean).pop() ||
              new URL(String(b.url)).hostname,
          )
        : id
    s.subscriptions = s.subscriptions.filter((x) => x !== aid)
    if (b.subscribed || target === 'follow') s.subscriptions.push(aid)
  } else if (area === 'playlists') {
    if (!id) {
      s.playlists.push({ id: next, name: String(b.name), track_ids: [] })
      return { id: next }
    }
    if (action === 'delete') s.playlists = s.playlists.filter((p) => p.id !== id)
    else {
      Object.assign(
        s.playlists.find((p) => p.id === id)!,
        b,
      )
      if (Array.isArray(b.track_ids))
        for (const tid of b.track_ids) change(s, 'inbox/' + tid, { status: 'kept' })
    }
  } else if (area === 'submissions') {
    const entry: Submission = {
      id: next,
      url: String(b.url || ''),
      username: s.user.username,
      status: 'review',
      title: String(b.title || 'New submission'),
      artist: 'Demo artist',
      album: 'Single',
      notes: '',
      candidates: [],
    }
    s.submissions.unshift(entry)
    admin.submissions.unshift(entry)
  } else if (area === 'app-passwords') {
    if (id) s.players = s.players.filter((p) => p.id !== id)
    else {
      s.players.push({ id: next, name: String(b.name) })
      return { password: 'DEMO-ONLY-' + next }
    }
  } else if (target === 'submissions') {
    const item = admin.submissions.find((x) => x.id === Number(action))!
    item.status = b.action === 'reject' ? 'rejected' : b.action === 'approve' ? 'approved' : 'unverified'
    const other = s.submissions.find((x) => x.id === item.id)
    if (other) other.status = item.status
    if (item.status !== 'rejected') {
      const artist = String(b.artist || item.artist)
      s.tracks.unshift({
        id: next,
        title: String(b.title || item.title),
        artist,
        album: String(b.album || item.album),
        artist_id: artistId(artist),
        duration: 180,
        verified: item.status === 'approved',
        genre: '',
        has_cover: false,
        added_at: now,
      })
      if (item.username === s.user.username || s.subscriptions.includes(artistId(artist)))
        s.inbox.unshift({ track_id: next, status: 'pending', added_at: now })
    }
  } else if (target === 'tracks' && path.endsWith('/candidates')) {
    const track = s.tracks.find((t) => t.id === Number(action))!
    return {
      candidates: [{ id: 'demo-match', title: track.title, artist: track.artist, album: track.album }],
    }
  } else if (target === 'tracks' && path.endsWith('/review')) {
    const track = s.tracks.find((t) => t.id === Number(action))!
    track.verified = b.action === 'approve'
    if (!track.verified) {
      track.title = String(b.title)
      track.artist = String(b.artist)
      track.artist_id = artistId(track.artist)
      track.album = String(b.album || '')
    }
  } else if (target === 'tracks' && path.endsWith('/delete')) {
    s.tracks = s.tracks.filter((t) => t.id !== Number(action))
    s.inbox = s.inbox.filter((t) => t.track_id !== Number(action))
    for (const p of s.playlists) p.track_ids = p.track_ids.filter((t) => t !== Number(action))
  } else if (target === 'invites') {
    if (action) admin.invites = admin.invites.filter((x) => x.id !== Number(action))
    else {
      admin.invites.push({ id: next, expires_at: new Date(next + 86400000).toISOString() })
      return { token: 'DEMO-ONLY-' + next }
    }
  } else if (target === 'users') admin.users = admin.users.filter((x) => x.id !== Number(action))
  else throw Error('Unknown demo operation')
  return {}
}
export function request(path: string, body?: Body): State | Result {
  if (path === 'reset') localStorage.removeItem(key)
  const s: DemoStore = JSON.parse(localStorage.getItem(key) || 'null') || seed()
  if (body && path !== 'reset') {
    const result = change(
      s,
      path,
      body instanceof FormData ? { title: (body.get('file') as File).name } : body,
    )
    localStorage.setItem(key, JSON.stringify(s))
    return result
  }
  localStorage.setItem(key, JSON.stringify(s))
  const { players, ...rest } = s
  return { ...rest, app_passwords: players }
}
