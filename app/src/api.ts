export type Track = {
  id: number
  title: string
  artist: string
  artist_id: number
  album: string
  genre: string
  duration: number
  verified: boolean
  added_at: string
  has_cover: boolean
  source_url?: string
  release_date?: string
  art?: number
}
export type Playlist = { id: number; name: string; track_ids: number[] }
export type User = { id: number; username: string; is_admin: boolean; revoked_at?: string }
export type Artist = { id: number; name: string; source_url?: string }
export type Submission = {
  id: number
  url: string
  status: string
  title: string
  artist: string
  album: string
  notes: string
  username?: string
  candidates: { id: string; title: string; artist: string; album: string }[]
}
export type State = {
  user: User
  csrf: string
  artists: Artist[]
  tracks: Track[]
  subscriptions: number[]
  inbox: { track_id: number; status: string; added_at: string }[]
  playlists: Playlist[]
  submissions: Submission[]
  app_passwords: { id: number; name: string }[]
  admin: {
    invites: { id: number; expires_at: string; used_at?: string; revoked_at?: string }[]
    users: User[]
    submissions: Submission[]
  } | null
}
export type Body = Record<string, unknown> | FormData
export type Result = {
  id?: number
  password?: string
  token?: string
  candidates?: Submission['candidates']
}
export const demo = import.meta.env.MODE === 'demo'
export class SignedOut extends Error {}
export async function request(path: string, body?: Body, csrf = '') {
  if (import.meta.env.MODE === 'demo') return (await import('./demo')).request(path, body)
  const upload = body instanceof FormData
  const res = await fetch(
    '/api/' + path,
    body
      ? {
          method: 'POST',
          headers: { ...(!upload && { 'Content-Type': 'application/json' }), 'X-CSRF-Token': csrf },
          body: upload ? body : JSON.stringify(body),
        }
      : { cache: 'no-store' },
  )
  if (res.status === 401 && !path.startsWith('auth/')) throw new SignedOut()
  const data = await res.json()
  if (!res.ok)
    throw new Error(
      Array.isArray(data.detail)
        ? data.detail.map((x: { msg: string }) => x.msg).join(', ')
        : data.detail || res.statusText,
    )
  return data
}
export function formatTime(seconds: number) {
  const sec = Math.floor(seconds)
  return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0')
}
