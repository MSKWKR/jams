import json
import secrets
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from jams.db import connect
from jams.main import bootstrap_admin, create_app

ADMIN_PASSWORD = secrets.token_urlsafe(16)
MEMBER_PASSWORD = secrets.token_urlsafe(16)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("JAMS_PUBLIC_ORIGIN", raising=False)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<html>JAMS</html>")
    app = create_app(data_dir=tmp_path / "data", static_dir=static, run_worker=False)
    bootstrap_admin(app.state.db_path, "admin", ADMIN_PASSWORD)
    return app


def local_client(app):
    return TestClient(app, base_url="http://localhost")


def sign_in(client, username="admin", password=ADMIN_PASSWORD):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    auth = response.json()
    return {"X-CSRF-Token": auth["csrf"]}


def invite(client, headers):
    response = client.post("/api/admin/invites", json={}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def register(client, token, username="member"):
    return client.post(
        "/api/auth/register",
        json={"username": username, "password": MEMBER_PASSWORD, "invite": token},
    )


def test_bootstrap_is_single_use(app):
    with pytest.raises(ValueError, match="already"):
        bootstrap_admin(app.state.db_path, "other-admin", ADMIN_PASSWORD)


def test_spa_and_authentication_boundary(app):
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/health").json() == {"ok": True}
        assert client.get("/artist/24").text == "<html>JAMS</html>"
        assert client.get("/rest/missing.view").text != "<html>JAMS</html>"
        assert client.get("/api/missing").status_code == 404
        assert client.get("/api/state").status_code == 401
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert response.status_code == 200
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie
        assert "SameSite=strict" in cookie
        assert "Secure" not in cookie
        assert response.headers["cache-control"] == "no-store"
        assert client.get("/api/state").json()["user"]["is_admin"]
        assert client.post("/api/admin/invites").status_code == 403
        token = response.json()["csrf"]
        headers = {"X-CSRF-Token": token, "Origin": "https://other.example"}
        assert client.post("/api/admin/invites", headers=headers).status_code == 403
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": token}).status_code == 200
        assert client.get("/api/state").status_code == 401

    app.state.public_origin = "https://JAMS.example:443"
    with TestClient(app, base_url="https://jams.example") as client:
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": ADMIN_PASSWORD},
            headers={"Origin": "https://jams.example"},
        )
        assert response.status_code == 200
        assert "Secure" in response.headers["set-cookie"]
        assert client.get("/api/state").status_code == 200


def test_invites_and_account_revocation(app):
    with local_client(app) as admin, local_client(app) as member, local_client(app) as extra:
        admin_headers = sign_in(admin)
        used = invite(admin, admin_headers)
        revoked = invite(admin, admin_headers)
        assert (
            admin.post(
                f"/api/admin/invites/{revoked['id']}/revoke", headers=admin_headers
            ).status_code
            == 200
        )
        assert register(member, revoked["token"]).status_code == 400
        response = register(member, used["token"])
        assert response.status_code == 201
        assert register(extra, used["token"], username="second").status_code == 400
        member_id = response.json()["user"]["id"]
        member_headers = {"X-CSRF-Token": response.json()["csrf"]}
        assert member.get("/api/state").json()["admin"] is None
        assert member.post("/api/admin/invites", headers=member_headers).status_code == 403
        assert (
            admin.post(f"/api/admin/users/{member_id}/revoke", headers=admin_headers).status_code
            == 200
        )
        assert member.get("/api/state").status_code == 401
        assert (
            member.post(
                "/api/auth/login", json={"username": "member", "password": MEMBER_PASSWORD}
            ).status_code
            == 401
        )
        assert all(
            "token" not in item for item in admin.get("/api/state").json()["admin"]["invites"]
        )


def test_private_playlists_inbox_and_shared_tracks(app):
    with local_client(app) as admin, local_client(app) as member:
        admin_headers = sign_in(admin)
        response = register(member, invite(admin, admin_headers)["token"])
        member_id = response.json()["user"]["id"]
        member_headers = {"X-CSRF-Token": response.json()["csrf"]}
        with closing(connect(app.state.db_path)) as db, db:
            db.execute("INSERT INTO artists (id, name) VALUES (1, 'Musician')")
            db.execute(
                "INSERT INTO tracks (id, title, artist, artist_id) VALUES (?, ?, ?, ?)",
                (1, "Song", "Musician", 1),
            )
            db.execute("INSERT INTO inbox (user_id, track_id) VALUES (?, 1)", (member_id,))
        assert (
            member.post(
                "/api/artists/1/subscription", json={"subscribed": True}, headers=member_headers
            ).status_code
            == 200
        )
        for inbox_status in ["dismissed", "pending"]:
            assert (
                member.post(
                    "/api/inbox/1", json={"status": inbox_status}, headers=member_headers
                ).status_code
                == 200
            )
            assert member.get("/api/state").json()["inbox"][0]["status"] == inbox_status
        assert (
            admin.post(
                "/api/inbox/1", json={"status": "dismissed"}, headers=admin_headers
            ).status_code
            == 404
        )
        response = member.post("/api/playlists", json={"name": " Mix "}, headers=member_headers)
        playlist = response.json()
        assert playlist["name"] == "Mix"
        endpoint = f"/api/playlists/{playlist['id']}"
        assert (
            member.post(endpoint, json={"track_ids": [1, 1]}, headers=member_headers).status_code
            == 200
        )
        assert (
            admin.post(endpoint, json={"name": "Other"}, headers=admin_headers).status_code == 404
        )
        assert (
            member.post(
                endpoint, json={"name": "Other", "track_ids": [900]}, headers=member_headers
            ).status_code
            == 404
        )
        snapshot = member.get("/api/state").json()
        assert snapshot["subscriptions"] == [1]
        assert snapshot["inbox"][0]["status"] == "kept"
        assert snapshot["playlists"] == [{"id": playlist["id"], "name": "Mix", "track_ids": [1, 1]}]
        assert admin.get("/api/state").json()["playlists"] == []
        assert admin.post("/api/admin/tracks/1/delete", headers=admin_headers).status_code == 200
        snapshot = member.get("/api/state").json()
        assert (
            snapshot["tracks"] == snapshot["inbox"] == snapshot["playlists"][0]["track_ids"] == []
        )


def test_app_password_record_is_private_and_revocable(app):
    with local_client(app) as admin:
        headers = sign_in(admin)
        response = admin.post("/api/app-passwords", json={"name": "Player"}, headers=headers)
        assert response.status_code == 201
        record = response.json()
        assert len(record["password"]) >= 32
        assert (
            admin.post(
                "/api/auth/login", json={"username": "admin", "password": record["password"]}
            ).status_code
            == 401
        )
        assert admin.get("/api/state").json()["app_passwords"] == [
            {name: record[name] for name in ("id", "name", "created_at")}
        ]
        assert (
            admin.post(f"/api/app-passwords/{record['id']}/revoke", headers=headers).status_code
            == 200
        )
        assert admin.get("/api/state").json()["app_passwords"] == []


def test_oversize_submission_bodies_are_rejected(app):
    with local_client(app) as client:
        response = client.post("/api/submissions/upload", headers={"Content-Length": "999999999"})
        assert response.status_code == 413


def test_member_upload_requires_permission_and_appears_only_to_member_and_admin(app):
    audio = {"file": ("example.wav", b"RIFF", "audio/wav")}
    with local_client(app) as admin, local_client(app) as member, local_client(app) as other:
        admin_headers = sign_in(admin)
        auth = register(member, invite(admin, admin_headers)["token"]).json()
        assert register(other, invite(admin, admin_headers)["token"], "other").status_code == 201
        headers = {"X-CSRF-Token": auth["csrf"]}
        endpoint = "/api/submissions/upload"
        assert (
            member.post(endpoint, files=audio, data={"rights_confirmed": "true"}).status_code == 403
        )
        assert (
            member.post(
                endpoint, files=audio, data={"rights_confirmed": "false"}, headers=headers
            ).status_code
            == 400
        )
        response = member.post(
            endpoint, files=audio, data={"rights_confirmed": "true"}, headers=headers
        )
        assert response.status_code == 201, response.text
        submission = response.json()
        candidate = {"id": "recording", "title": "Matched", "artist": "Musician"}
        with closing(connect(app.state.db_path)) as db, db:
            db.execute(
                "UPDATE ingestion_submissions SET candidates_json = ? WHERE submission_id = ?",
                (json.dumps([candidate]), submission["id"]),
            )
        member_state = member.get("/api/state").json()
        assert member_state["submissions"][0]["candidates"] == [candidate]
        assert other.get("/api/state").json()["submissions"] == []
        admin_state = admin.get("/api/state").json()
        assert admin_state["admin"]["submissions"][0]["username"] == "member"
        assert admin_state["admin"]["submissions"][0]["candidates"] == [candidate]


def test_authentication_ip_rate_limit(app):
    with local_client(app) as client, closing(connect(app.state.db_path)) as db:
        from jams.auth import rate_limit

        for _ in range(30):
            rate_limit(db, "auth-ip", "testclient", limit=30, seconds=900)
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert response.status_code == 429
        assert int(response.headers["Retry-After"]) > 0


def test_admin_rematch_is_allowlisted_and_preserves_library(app, monkeypatch):
    from jams import audio_ingest

    candidate = {"id": "from-lookup", "title": "Matched", "artist": "One", "album": "EP"}
    monkeypatch.setattr(audio_ingest, "candidates", lambda *_: [candidate])
    with local_client(app) as admin, local_client(app) as member:
        headers = sign_in(admin)
        registered = register(member, invite(admin, headers)["token"]).json()
        user_headers = {"X-CSRF-Token": registered["csrf"]}
        with closing(connect(app.state.db_path)) as db, db:
            db.execute("INSERT INTO tracks (id,title,artist) VALUES (1,'Unknown','One')")
        member.post(
            "/api/inbox/1", json={"status": "kept"}, headers=user_headers
        ).raise_for_status()
        url = "/api/admin/tracks/1/"
        assert member.post(url + "candidates", headers=user_headers).status_code == 403
        assert admin.post(url + "candidates", headers=headers).json()["candidates"] == [candidate]
        body = {"action": "approve", "candidate_id": "invented"}
        assert admin.post(url + "review", json=body, headers=headers).status_code == 422
        body["candidate_id"] = candidate["id"]
        admin.post(url + "review", json=body, headers=headers).raise_for_status()
        state = member.get("/api/state").json()
        assert state["tracks"][0]["title"] == "Matched" and state["tracks"][0]["verified"]
        assert state["inbox"][0]["status"] == "kept"
        assert admin.post(url + "review", json=body, headers=headers).status_code == 422
