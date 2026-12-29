import { expect, it } from 'vitest'
import { change, seed } from './demo'
import { formatTime } from './api'
it('moves a track between the inbox and the library without duplicating it', () => {
  const state = seed()
  for (const status of ['kept', 'dismissed', 'pending']) {
    change(state, 'inbox/1', { status })
    expect(state.inbox.filter((x) => x.track_id === 1).map((x) => x.status)).toEqual([status])
  }
})
it('keeps playlist tracks and cleans up deleted recordings', () => {
  const s = seed()
  change(s, 'playlists/1', { track_ids: [2, 3] })
  expect(s.inbox.find((i) => i.track_id === 2)?.status).toBe('kept')
  change(s, 'admin/tracks/2/delete', {})
  expect(s.playlists[0].track_ids).toEqual([3])
  expect(s.tracks.some((t) => t.id === 2)).toBe(false)
})
it('accepts a reviewer correction and records the unverified tier', () => {
  const state = seed()
  change(state, 'admin/submissions/2/review', { action: 'unverified', title: 'Live session' })
  expect(state.tracks[0]).toMatchObject({ title: 'Live session', verified: false })
  expect(state.inbox[0].track_id).toEqual(state.tracks[0].id)
})
it('displays fractional song durations as minutes and seconds', () => {
  expect(formatTime(243.751)).toBe('4:03')
})
