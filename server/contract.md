# JAMS server contract

All IDs are integers. Dates are UTC ISO 8601 strings. Mutations take JSON except where an integration documents otherwise. Successful mutations return `{"ok":true}` unless noted. Errors use `{"detail":"…"}` (or Pydantic validation details). Authenticated API mutations require `X-CSRF-Token` from the session/state response. Session cookie is HttpOnly. GET /health is public.

- POST /api/auth/login {username,password}, POST /api/auth/register {username,password,invite} return {user,csrf}, setting the cookie. POST /api/auth/logout clears the cookie.
- GET /api/state returns {user,csrf,artists,tracks,subscriptions,inbox,playlists,submissions,app_passwords,admin}. User is {id,username,is_admin}. Admin is null for regular users, otherwise {invites,users,submissions}. Subscriptions is an array of artist IDs.
- Artist is {id,name,source_url}. Track is {id,title,artist,artist_id,album,duration,size,content_type,verified,added_at,has_cover,genre,source_url,release_date}. GET /api/tracks/{id}/cover requires the session.
- Inbox is [{track_id,status,added_at}], status is pending/kept/dismissed. POST /api/inbox/{track_id} {status:"pending"|"kept"|"dismissed"}. Kept items form the personal library. A catalog track can be kept directly.
- POST /api/artists/{artist_id}/subscription {subscribed:boolean}. POST /api/artists/follow {url} returns the artist.
- Playlist is {id,name,track_ids}. POST /api/playlists {name} returns {id,name,track_ids}. POST /api/playlists/{id} {name?,track_ids?} replaces the supplied fields. Adding tracks to a playlist marks the tracks kept. POST /api/playlists/{id}/delete.
- POST /api/submissions {url} returns the submission. A submission is {id,user_id,url,status,title,artist,album,notes,track_id,created_at,candidates}; candidates is an array. Admin submissions additionally have username. Status is pending/approved/unverified/rejected, with intermediate states determined by ingestion. POST /api/admin/submissions/{id}/review {action:"approve"|"unverified"|"reject",candidate_id?,title?,artist?,album?,notes?}. POST /api/admin/tracks/{id}/delete.
- POST /api/admin/invites {} returns {id,token,created_at,expires_at,used_at,revoked_at}; raw token is only returned at creation. POST /api/admin/invites/{id}/revoke. POST /api/admin/users/{id}/revoke. Admin users add {revoked_at}.
- POST /api/app-passwords {name} returns {id,name,password,created_at}; raw password is only returned at creation. State app_passwords contains {id,name,created_at}. POST /api/app-passwords/{id}/revoke.

SQLite uses named row fields and foreign keys. `jams.db.get_db(request)` is the FastAPI dependency. `jams.db.connect(path)` returns a SQLite connection, and the app exposes `app.state.data_dir` and `app.state.db_path`. Paths in tracks are relative to the data directory. Timestamps default to UTC ISO 8601.

- users(id,username,password_hash,is_admin,created_at,revoked_at)
- app_passwords(id,user_id,name,password,created_at,revoked_at), random secret stored to support Subsonic salt authentication. Never serialize password in a listing.
- artists(id,name,source_url), tracks(id,title,artist,album,artist_id,duration,size,content_type,audio_path,cover_path,verified,added_at,genre,source_url,release_date)
- subscriptions(user_id,artist_id,created_at)
- inbox(user_id,track_id,status,added_at,updated_at)
- playlists(id,user_id,name,created_at,updated_at), playlist_tracks(playlist_id,track_id,position)
- submissions(id,user_id,url,status,title,artist,album,notes,track_id,created_at)

## Ingestion

- POST /api/artists/follow `{url}` follows a supported artist source and returns `{id,name,source_url}`. An initial source-derived display name can be updated after discovery. Followed source artists are polled periodically.
- POST /api/submissions/upload uses multipart fields `file` (authorized local audio, up to 64 MiB), `rights_confirmed=true`, and optional `source_url` (a supported source track URL). Supplying a source URL links the upload to existing discovery metadata and subscriptions when available. Returns a submission.
- Submission statuses are `pending` (queued), `metadata-only` (discovered and awaiting authorized audio), `review` (authorized audio ready for review), `approved` (verified recording), `unverified` (accepted source metadata), and `rejected`. Items in an album URL are separate submissions. Scheduled releases without authorized audio appear as metadata-only submissions.
- Each candidate has `{id,title,artist,album,release_date,score}`. The ID is a MusicBrainz recording UUID. Admin review `approve` requires a supplied candidate ID. `unverified` uses sanitized source/file metadata. Both require staged authorized audio. `reject` works on metadata-only or ready submissions. Notes are optional.
- Tracks additionally expose `genre`, `source_url`, and `release_date`. Artists additionally expose `source_url`.

## Revisiting a recording

An admin can POST `/api/admin/tracks/{id}/candidates` to refresh the MusicBrainz candidates for a published title and artist. POST `/api/admin/tracks/{id}/review` accepts `{action:"approve",candidate_id}` from that lookup or `{action:"unverified",title,artist,album}`. A successful revision consumes the candidate list. The track ID and audio stay in place.
