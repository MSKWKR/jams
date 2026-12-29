#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
server=${JAMS_IMAGE:-jams-server:local}
worker=${JAMS_CRAWLER_IMAGE:-jams-crawler:local}
docker build -f server/Dockerfile -t "$server" .
docker build -f crawler/Dockerfile -t "$worker" .
project="jams-smoke-$$"
export JAMS_IMAGE="$server" JAMS_CRAWLER_IMAGE="$worker"
export JAMS_DATA_DIR=/unused JAMS_PUBLIC_ORIGIN=http://127.0.0.1 TS_AUTHKEY=unused
# Never bring up Tailscale or mount the operator's data or configuration during CI.
unset JAMS_OPENROUTER_API_KEY JAMS_ACOUSTID_KEY
override=$(mktemp)
cat > "$override" <<'YAML'
services:
  jams:
    volumes: !override [scratch:/data, staging:/staging]
volumes:
  scratch: {}
YAML
compose=(docker compose --env-file /dev/null -p "$project" -f compose.yaml -f "$override")
cleanup() {
  "${compose[@]}" down --volumes --timeout 3
  rm -f "$override"
}
trap cleanup EXIT
"${compose[@]}" up -d --no-build --pull never --wait --wait-timeout 65 jams egress crawler
"${compose[@]}" exec -T jams python - <<'PY'
import os
import subprocess
from pathlib import Path

import httpx

from jams.main import bootstrap_admin

assert os.getuid() == 10001
for tool in ("ffmpeg", "ffprobe", "fpcalc"):
    subprocess.run([tool, "-version"], check=True, stdout=subprocess.DEVNULL)
bootstrap_admin(Path("/data/jams.sqlite3"), "smoke", "temporary test credential")
with httpx.Client(base_url="http://127.0.0.1:8787") as client:
    assert client.get("/health").json()["ok"]
    assert "<title>JAMS</title>" in client.get("/").text
    assert client.get("/api/state").status_code == 401
    result = client.post("/api/auth/login", json={"username":"smoke","password":"temporary test credential"})
    assert result.is_success
    assert client.get("/api/state").json()["user"]["is_admin"]
    headers = {"X-CSRF-Token":result.json()["csrf"]}
    password = client.post("/api/app-passwords",json={"name":"Phone"},headers=headers).json()["password"]
    params = {"u":"smoke","p":password,"v":"1.16.1","c":"test","f":"json"}
    assert client.get("/rest/ping.view", params=params).json()["subsonic-response"]["status"] == "ok"
    assert Path("/staging/pending").is_dir()
    # Exercise the actual upload/inspection/review/playback path with eight seconds of silence.
    import io
    import time
    import wave
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav:
        wav.setparams((1, 2, 8000, 0, "NONE", "uncompressed"))
        wav.writeframes(bytes(9 * 8000 * 2))
    upload = client.post("/api/submissions/upload", headers=headers, data={"rights_confirmed":"true"},
                         files={"file":("silence.wav",buf.getvalue(),"audio/wav")})
    upload.raise_for_status()
    submission_id = upload.json()["id"]
    for _ in range(30):
        entry = client.get("/api/state").json()["submissions"][0]
        if entry["status"] != "pending":
            break
        time.sleep(0.5)
    assert entry["status"] == "review", entry
    client.post(f"/api/admin/submissions/{submission_id}/review", headers=headers,
                json={"action":"unverified","artist":"Test","title":"Silence"}).raise_for_status()
    playlist = client.get("/rest/getPlaylist.view",params={**params,"id":"preview"}).json()
    song = playlist["subsonic-response"]["playlist"]["entry"][0]
    stream = client.get("/rest/stream.view",params={**params,"id":song["id"]},headers={"Range":"bytes=0-3"})
    assert stream.status_code == 206 and stream.content == b"RIFF"
    encoded = client.get("/rest/stream.view",params={**params,"id":song["id"],"format":"mp3"})
    assert encoded.headers["content-type"] == "audio/mpeg" and encoded.content
    client.get("/rest/star.view",params={**params,"id":song["id"]}).raise_for_status()
    assert client.get("/api/state").json()["inbox"][0]["status"] == "kept"
PY
"${compose[@]}" exec -T crawler python - <<'PY'
import os
from pathlib import Path
import socket

assert os.getuid() == 10001
assert not Path("/data/jams.sqlite3").exists()
assert "JAMS_OPENROUTER_API_KEY" not in os.environ
assert os.access("/staging/results",os.W_OK)
with socket.create_connection(("egress",3128),timeout=4) as s:
    s.sendall(b"CONNECT example.org:443 HTTP/1.1\r\n\r\n")
    assert b"403" in s.recv(512)
PY
