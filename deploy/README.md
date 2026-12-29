# Running JAMS on a private tailnet

Use a Docker Compose host or a TrueNAS installation with Docker Compose. The deployment has one trusted app container, a stateless crawler, an egress proxy for that crawler and a Tailscale userspace sidecar. It publishes no host ports. Tailscale Serve proxies HTTPS to the application and Funnel is disabled.

## First start

1. Create one local dataset, for example `/mnt/tank/apps/jams`, writable by UID and GID 10001. SQLite WAL, staged uploads and published originals must be on the same filesystem. Publication uses hard links. Keep the dataset private.
2. Copy `.env.example` to `.env`, set permissions to 0600, then set `JAMS_DATA_DIR`, `TS_AUTHKEY`, `TS_HOSTNAME` and `JAMS_PUBLIC_ORIGIN`. Use the actual HTTPS origin, for example `https://jams.your-tailnet.ts.net`. Enable HTTPS for the tailnet and restrict access to invited people using your tailnet configuration.
3. For a release, set both `JAMS_IMAGE` and `JAMS_CRAWLER_IMAGE` to the complete `repository@sha256:…` references printed by CI. Run from the project root, keeping `deploy/tailscale-serve.json` beside the Compose project.

```sh
docker compose config --quiet
docker compose pull
docker compose run --rm --no-deps jams python -m jams.main bootstrap-admin admin
docker compose up --no-build -d
docker compose ps
```

For a local source build, leave the two image variables unset and replace the pull step with `docker compose build jams crawler && docker compose pull tailscale`. The first administrator is created once, with a password entered interactively. Tailscale state persists in a named volume. On subsequent upgrades, use new digest references and repeat the pull and up steps. Keep the last working references and a dataset snapshot before upgrading.

## What crosses each boundary

- The server holds the database, local originals, identities, sessions, reviewer decisions, and optional metadata service keys. It runs FFmpeg, ffprobe and fpcalc on submitted files with bounded execution times. It can contact MusicBrainz, AcoustID and OpenRouter.
- The crawler reads public source URLs and writes bounded metadata through a staging volume. Its only Docker network is internal. Its HTTPS proxy permits port 443 on www.youtube.com and Bandcamp subdomains, resolves to a public IPv4 address, and rejects other destinations. The crawler has no DB, originals, account secrets or API keys.
- MusicBrainz searches may send title and artist. Set `JAMS_METADATA_USER_AGENT` to identify your installation. With `JAMS_ACOUSTID_KEY`, a fingerprint and duration can identify candidate recordings. With `JAMS_OPENROUTER_API_KEY`, Jev receives selected metadata and candidate records. The model defaults to `typesafe/jev-1.16` and is configurable with `JAMS_JEV_MODEL`. A decision can select only a listed ID. Missing keys, uncertain results or failed lookups route eligible files to manual review.
- Account passwords use scrypt. The database stores recoverable random player credentials for legacy Subsonic challenge responses. Restrict snapshots and backups as carefully as live data. Do not enable access logs that capture query strings. Revoking a member invalidates their active sessions and player credentials.

## Limits and maintenance

The default poll interval is six hours. Each source is limited to one request per second by the worker and each poll returns up to 20 tracks. A public site can change its markup, block requests or omit releases. No paid or signed-in source access is used.

Each account has 10 daily submissions, up to 50 followed artists and 50 playlists with 500 entries each. Audio uploads are limited to 64 MiB and one concurrent upload per server process. The server holds at most 20 pending uploads. Unresolved uploaded audio expires after 30 days. The originals quota is 100 GiB. Daily metadata lookup and Jev budgets are 40 and 20 requests respectively. The model budget is a request count, not a cost guarantee.

Store backups of the whole data dataset. Stop the app before a file-by-file copy or restoration. Preserve SQLite, its WAL, upload directories, audio, covers, and ownership together. The `cache/subsonic` tree contains derived data only. Monitor free space and remove that tree while the app is stopped to reclaim space. The cache does not automatically evict old entries.

Check `docker compose logs --tail=100 jams crawler egress` if submissions remain pending. A metadata-only result means an authorized audio file is still needed. Use the submission's **Add file** action to keep its source association. If the web login fails behind Serve, verify that the origin shown by the browser exactly matches `JAMS_PUBLIC_ORIGIN`.
