# JAMS

A shared music catalog with a separate inbox, library, and playlists for each member. The English and 繁體中文 web app handles curation. Playback uses Subsonic clients.

**[Try the public demo](https://mskwkr.github.io/jams-demo/)** · [Static demo repository](https://github.com/MSKWKR/jams-demo) · [HTTP API](server/contract.md) · [Run on TrueNAS](deploy/README.md)

The demo opens as an administrator with fictional releases. Try keeping a track, following an artist, creating a playlist, or reviewing a submission. Changes stay in this browser and can be cleared under **Settings → Reset demo**. Import, membership, and device setup are simulated. The site contains no playable recordings and has no connection to a private server.

## Using a private instance

1. An administrator creates a single-use link under **Settings → Members & invites**. Each invite expires after seven days. The recipient needs access to the same tailnet.
2. Choose **Artists → Follow an artist** and enter a public YouTube channel, YouTube Music channel, or Bandcamp artist link. **Add music** also accepts individual YouTube links and Bandcamp tracks or albums. The bell opens submission history.
3. A link finds public metadata and checks for matching audio already in the shared catalog. A new recording needs a file you have permission to share. Choose **Add file** on a submission or **Add music → Upload file**. The crawler never downloads source audio or uses private source accounts.
4. Administrators resolve uncertain matches under **Review queue**. Pick a suggested recording, correct the tags and accept them as unverified, or reject the file. **Track details → Review catalog match** can refresh candidates later without changing playlist references.
5. Choose **Connect a player** to generate a separate password for each device. In Amperfy or Symfonium, use the Subsonic provider, the site's HTTPS origin, your username, and the generated app password. Revoke it from the same screen to disconnect that device.
6. Each player browses the user's kept library and a managed **Preview Inbox** playlist. Starring a pending song keeps it. Unstarring a kept song dismisses it. Adding a track to a personal playlist from the web app keeps it. Ordinary members cannot change other members' lists or approve shared metadata.

## Development

Use Python 3.12 or newer with uv, Node 22.12 or newer, npm, FFmpeg (including ffprobe), and Chromaprint's fpcalc. Docker Compose is required for the isolated crawler and the deployment test.

```sh
cd app
npm ci --ignore-scripts
npm run demo                     # Vite with browser-only sample data
npm run build:demo               # Pages files in test-results/demo/
npm run build                    # real PWA in dist/
```

For a local private instance, build the real PWA first. From the repository root run the following commands.

```sh
cd server
uv sync --frozen
uv run python -m jams.main bootstrap-admin admin
uv run uvicorn jams.main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open http://127.0.0.1:8000 or run `npm run dev` in `app/` for hot reload. SQLite and original files live in `server/data/` by default. Local uploads work with this server alone. Link lookups and polling require the crawler. Use [the Compose setup](deploy/README.md) to run the full stack. No fixture account is enabled in the production app.

## Checks

```sh
(cd server && uv run ruff check . ../crawler && uv run ruff format --check . ../crawler)
(cd server && PYTHONPATH=.:.. uv run pytest -q tests ../crawler && uv run pip-audit --strict)
(cd app && npm run lint && npm test && npm audit --audit-level=moderate)
(cd app && npx playwright install chromium && npx tsc -p e2e && npm run e2e)
python3 -I .github/scripts/check_pins.py --upstream
python3 -B .github/scripts/test_check_sarif.py
bash deploy/smoke.sh
```

The smoke test creates disposable volumes and an isolated Compose project. It uploads silence, exercises admin review, ranged streaming, transcoding and starring, then checks the crawler's restricted network. It does not start Tailscale.

## CI and publishing

The [CI workflow](.github/workflows/ci.yml) follows JACOB's pattern. It runs on pull requests, main pushes and a weekly schedule. The **CI gate** requires every job to succeed, including both Python versions, app checks, browser tests, image smoke and Trivy checks, full-history Gitleaks, workflow validation, and CodeQL for Python, TypeScript/JavaScript and Actions. Medium or higher Trivy and CodeQL security findings block the gate. npm audit blocks moderate and higher findings. Python dependency auditing fails on any reported vulnerability. Actions are pinned to commits, utility images to digests.

On a source repository with Actions and CodeQL enabled, make **CI gate** a required check on main. To opt into Docker Hub publication, set repository variable `PUBLISH_IMAGES=true` and secrets `DOCKERHUB_USERNAME` and `DOCKERHUB_TOKEN`. A successful main push loads and verifies the two scanned archives, pushes commit-tagged images, and writes the immutable deployment references to the job summary.

The Pages site uses the separate public `MSKWKR/jams-demo` repository. Publish only the contents of the `pages-demo` artifact or `app/test-results/demo/`, including `.nojekyll`, to its main branch. The build uses relative paths, the demo API stand-in, and a connect policy that blocks outgoing API calls. The live server and its data stay private.

SoundCloud and graph-based recommendations are outside this first release.
