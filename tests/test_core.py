"""Unit tests for nd3u_core (stdlib only, no GTK required)."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import nd3u_core as core  # noqa: E402


def _md5(value: str) -> str:
    return hashlib.md5(value.encode("utf-8")).hexdigest()


class MockNavidrome:
    """Tiny in-memory Navidrome stand-in for REST tests."""

    def __init__(self) -> None:
        self.username = "tester"
        self.password = "s3cret"
        self.valid_token = "token-1"
        self.token_counter = 1
        self.login_calls = 0
        self.fail_logins = False
        self.albums = [
            {"id": f"al{i}", "name": f"Album {i}", "albumArtist": f"Artist {i}", "maxYear": 2000 + i}
            for i in range(5)
        ]
        self.songs = {
            "al1": [
                {"id": f"sg{i}", "title": f"Song {i}", "artist": "Artist 1", "duration": 100 + i, "songNumber": i}
                for i in range(5)
            ],
            "al2": [
                {"id": "sga", "title": "A", "artist": "Artist 2", "duration": 10},
                {"id": "sgb", "title": "B", "artist": "Artist 2", "duration": 20},
            ],
        }
        self.playlists = [
            {
                "id": "pl1",
                "name": "Road Trip",
                "comment": "Driving songs",
                "ownerName": "tester",
                "songCount": 3,
            },
            {
                "id": "pl2",
                "name": "Chill",
                "comment": "",
                "ownerName": "other",
                "songCount": 0,
            },
            {
                "id": "pl3",
                "name": "Alpha",
                "comment": "Start here",
                "ownerName": "tester",
                "songCount": 2,
            },
        ]
        self.playlist_tracks = {
            "pl1": [
                {
                    "id": "1",
                    "mediaFileId": "sg0",
                    "playlistId": "pl1",
                    "title": "Song 0",
                    "artist": "Artist 1",
                    "duration": 100,
                },
                {
                    "id": "2",
                    "mediaFileId": "sga",
                    "playlistId": "pl1",
                    "title": "A",
                    "artist": "Artist 2",
                    "duration": 10,
                },
                {
                    "id": "3",
                    "mediaFileId": "sg0",
                    "playlistId": "pl1",
                    "title": "Song 0",
                    "artist": "Artist 1",
                    "duration": 100,
                },
            ],
            "pl2": [],
            "pl3": [
                {
                    "id": "1",
                    "mediaFileId": "sgb",
                    "playlistId": "pl3",
                    "title": "B",
                    "artist": "Artist 2",
                    "duration": 20,
                },
                {
                    "id": "2",
                    "mediaFileId": "sg1",
                    "playlistId": "pl3",
                    "title": "Song 1",
                    "artist": "Artist 1",
                    "duration": 101,
                },
            ],
        }
        self.album_requests: list[dict[str, list[str]]] = []
        self.song_requests: list[dict[str, list[str]]] = []
        self.playlist_requests: list[dict[str, list[str]]] = []
        self.playlist_track_requests: list[dict[str, list[str]]] = []
        self.cover_requests: list[dict[str, list[str]]] = []
        self.cover_missing = False
        self.cover_json_error = False
        self.shares: dict[str, dict] = {}
        self.share_counter = 0
        self.sharing_disabled = False
        self.share_m3u_requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # silence test server
                pass

            def _send_json(self, code, payload, extra_headers=None):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, code, body, content_type, extra_headers=None):
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (extra_headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self):
                header = self.headers.get("X-ND-Authorization", "")
                return header == f"Bearer {outer.valid_token}"

            def _subsonic_authorized(self, query):
                salt = query.get("s", [""])[0]
                token = query.get("t", [""])[0]
                return query.get("u", [""])[0] == outer.username and token == _md5(outer.password + salt)

            def _send_subsonic_error(self, code, message):
                self._send_json(
                    200,
                    {"subsonic-response": {"status": "failed", "error": {"code": code, "message": message}}},
                )

            def do_POST(self):
                parts = urlsplit(self.path)
                if parts.path != "/auth/login":
                    self._send_json(404, {"error": "not found"})
                    return
                outer.login_calls += 1
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    data = json.loads(self.rfile.read(length) or b"{}")
                except json.JSONDecodeError:
                    self._send_json(422, {"error": "invalid payload"})
                    return
                if (
                    outer.fail_logins
                    or data.get("username") != outer.username
                    or data.get("password") != outer.password
                ):
                    self._send_json(401, {"error": "Invalid username or password"})
                    return
                outer.token_counter += 1
                outer.valid_token = f"token-{outer.token_counter}"
                salt = f"sa{outer.token_counter:04d}"
                self._send_json(
                    200,
                    {
                        "id": "u1",
                        "username": outer.username,
                        "token": outer.valid_token,
                        "subsonicSalt": salt,
                        "subsonicToken": _md5(outer.password + salt),
                    },
                )

            def do_GET(self):
                parts = urlsplit(self.path)
                query = parse_qs(parts.query)
                if parts.path == "/api/album":
                    if not self._authorized():
                        self._send_json(401, {"error": "Not authenticated"})
                        return
                    outer.album_requests.append(query)
                    rows = list(outer.albums)
                    if query.get("_sort", [""])[0] == "artist":
                        rows.sort(key=lambda a: a["albumArtist"].casefold())
                    start = int(query.get("_start", ["0"])[0])
                    end = int(query.get("_end", [str(len(rows))])[0])
                    page = rows[start:end]
                    self._send_json(200, page, {"X-Total-Count": str(len(rows))})
                    return
                if parts.path.startswith("/api/album/"):
                    if not self._authorized():
                        self._send_json(401, {"error": "Not authenticated"})
                        return
                    ident = parts.path.rsplit("/", 1)[1]
                    match = [a for a in outer.albums if a["id"] == ident]
                    if not match:
                        self._send_json(404, {"error": "not found"})
                    else:
                        self._send_json(200, match[0])
                    return
                if parts.path == "/api/song":
                    if not self._authorized():
                        self._send_json(401, {"error": "Not authenticated"})
                        return
                    outer.song_requests.append(query)
                    album_id = query.get("album_id", [""])[0]
                    rows = list(outer.songs.get(album_id, []))
                    start = int(query.get("_start", ["0"])[0])
                    end = int(query.get("_end", [str(len(rows))])[0])
                    page = rows[start:end]
                    self._send_json(200, page, {"X-Total-Count": str(len(rows))})
                    return
                if parts.path == "/api/playlist":
                    if not self._authorized():
                        self._send_json(401, {"error": "Not authenticated"})
                        return
                    outer.playlist_requests.append(query)
                    rows = list(outer.playlists)
                    if query.get("_sort", [""])[0] == "name":
                        rows.sort(key=lambda p: p["name"].casefold())
                    start = int(query.get("_start", ["0"])[0])
                    end = int(query.get("_end", [str(len(rows))])[0])
                    page = rows[start:end]
                    self._send_json(200, page, {"X-Total-Count": str(len(rows))})
                    return
                if parts.path.startswith("/api/playlist/"):
                    if not self._authorized():
                        self._send_json(401, {"error": "Not authenticated"})
                        return
                    rest = parts.path[len("/api/playlist/") :]
                    if rest.endswith("/tracks"):
                        ident = rest[: -len("/tracks")]
                        outer.playlist_track_requests.append(query)
                        if not any(p["id"] == ident for p in outer.playlists):
                            self._send_json(404, {"error": "not found"})
                            return
                        rows = list(outer.playlist_tracks.get(ident, []))
                        if query.get("_sort", [""])[0] == "id":
                            def track_order(track):
                                value = str(track.get("id", ""))
                                return (0, int(value)) if value.isdigit() else (1, value)

                            rows.sort(key=track_order)
                        start = int(query.get("_start", ["0"])[0])
                        end = int(query.get("_end", [str(len(rows))])[0])
                        page = rows[start:end]
                        self._send_json(200, page, {"X-Total-Count": str(len(rows))})
                        return
                    ident = rest
                    match = [p for p in outer.playlists if p["id"] == ident]
                    if not match:
                        self._send_json(404, {"error": "not found"})
                    else:
                        self._send_json(200, match[0])
                    return
                if parts.path == "/rest/getCoverArt":
                    outer.cover_requests.append(query)
                    if outer.cover_missing:
                        self._send_json(404, {"error": "not found"})
                        return
                    if outer.cover_json_error:
                        self._send_json(200, {"subsonic-response": {"status": "failed"}})
                        return
                    if not self._subsonic_authorized(query):
                        self._send_json(401, {"error": "bad auth"})
                        return
                    ident = query.get("id", [""])[0]
                    self._send_bytes(200, f"PNG:{ident}".encode(), "image/png")
                    return
                if parts.path == "/rest/createShare":
                    if outer.sharing_disabled:
                        self._send_bytes(501, b"sharing disabled", "text/plain")
                        return
                    if not self._subsonic_authorized(query):
                        self._send_subsonic_error(40, "Wrong username or password")
                        return
                    album_id = query.get("id", [""])[0]
                    known_ids = {a["id"] for a in outer.albums} | {p["id"] for p in outer.playlists}
                    if not album_id or album_id not in known_ids:
                        self._send_subsonic_error(70, "Album not found")
                        return
                    outer.share_counter += 1
                    share_id = f"sh{outer.share_counter}"
                    share = {
                        "id": share_id,
                        "url": f"{outer.url}/public/{share_id}",
                        "description": query.get("description", [""])[0],
                        "expires": query.get("expires", [""])[0],
                        "downloadable": query.get("downloadable", ["false"])[0] == "true",
                        "album_id": album_id,
                    }
                    outer.shares[share_id] = share
                    self._send_json(200, {"subsonic-response": {"status": "ok", "shares": {"share": [share]}}})
                    return
                if parts.path == "/rest/deleteShare":
                    if outer.sharing_disabled:
                        self._send_bytes(501, b"sharing disabled", "text/plain")
                        return
                    if not self._subsonic_authorized(query):
                        self._send_subsonic_error(40, "Wrong username or password")
                        return
                    share_id = query.get("id", [""])[0]
                    if share_id not in outer.shares:
                        self._send_subsonic_error(70, "Share not found")
                        return
                    del outer.shares[share_id]
                    self._send_json(200, {"subsonic-response": {"status": "ok"}})
                    return
                if parts.path.startswith("/public/") and parts.path.endswith("/m3u"):
                    share_id = parts.path.split("/")[2]
                    outer.share_m3u_requests.append(share_id)
                    share = outer.shares.get(share_id)
                    if share is None:
                        self._send_bytes(404, b"Share not found", "text/plain")
                        return
                    body = (
                        "#EXTM3U\n"
                        f"#PLAYLIST:{share['description'] or share_id}\n"
                        "#EXTINF:10,Artist - Song\n"
                        f"{outer.url}/public/s/{share_id}-token\n"
                    ).encode("utf-8")
                    self._send_bytes(200, body, "audio/x-mpegurl")
                    return
                self._send_json(404, {"error": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class NormalizeServerTests(unittest.TestCase):
    def test_normalize_variants(self):
        self.assertEqual(core.normalize_server("music.example.com"), "https://music.example.com")
        self.assertEqual(core.normalize_server("https://music.example.com/"), "https://music.example.com")
        self.assertEqual(core.normalize_server(" https://music.example.com/app/ "), "https://music.example.com")
        self.assertEqual(core.normalize_server("http://host:4533/navidrome/"), "http://host:4533/navidrome")
        self.assertEqual(core.normalize_server("https://host/base/app"), "https://host/base")

    def test_normalize_rejects_bad_values(self):
        for value in ("", "   ", "ftp://host", "https://", "https://host/?x=1", "https://host/#frag"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    core.normalize_server(value)


class ConfigTests(unittest.TestCase):
    def test_save_load_permissions_and_atomicity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nested" / "nd3u" / "config.json"
            cfg = {"server": "https://music.example.com", "username": "юзер", "password": "p@ss\"word"}
            core.save_config(cfg, path)
            self.assertEqual(core.load_config(path), cfg)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
            # No temp files left behind
            self.assertEqual([p.name for p in path.parent.iterdir()], ["config.json"])

    def test_missing_config_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(core.load_config(Path(tmp) / "missing.json"), {})

    def test_invalid_config_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(core.ConfigError):
                core.load_config(path)
            path.write_text("[]", encoding="utf-8")
            with self.assertRaises(core.ConfigError):
                core.load_config(path)

    def test_resolve_env_credentials(self):
        stored = {"server": "https://a", "username": "u", "password": "p"}
        creds, overrode = core.resolve_env_credentials(stored, {})
        self.assertEqual(creds, stored)
        self.assertFalse(overrode)
        creds, overrode = core.resolve_env_credentials(
            stored, {"ND3U_SERVER": "https://a", "ND3U_PASSWORD": "new"}
        )
        self.assertEqual(creds["server"], "https://a")
        self.assertEqual(creds["password"], "new")
        self.assertTrue(overrode)
        creds, overrode = core.resolve_env_credentials({}, {"ND3U_USERNAME": "envuser"})
        self.assertEqual(creds, {"server": "", "username": "envuser", "password": ""})
        self.assertTrue(core.credentials_complete({**stored}))

    def test_tokens_for_credentials_only_when_unchanged(self):
        cfg = {
            "server": "https://music.example.com/",
            "username": "u",
            "password": "p",
            "token": "tok",
            "subsonicSalt": "salt",
            "subsonicToken": "stok",
        }
        tokens = core.tokens_for_credentials(cfg, "https://music.example.com", "u", "p")
        self.assertEqual(
            tokens,
            {"token": "tok", "subsonic_salt": "salt", "subsonic_token": "stok"},
        )
        self.assertIsNone(core.tokens_for_credentials(cfg, "https://music.example.com", "u", "other"))
        self.assertIsNone(core.tokens_for_credentials(cfg, "https://other.example.com", "u", "p"))
        self.assertIsNone(core.tokens_for_credentials(cfg, "https://music.example.com", "x", "p"))
        self.assertIsNone(core.tokens_for_credentials({}, "https://music.example.com", "u", "p"))
        # Missing token fields are fine; caller logs in.
        tokens = core.tokens_for_credentials({"server": "https://a", "username": "u", "password": "p"}, "https://a", "u", "p")
        self.assertEqual(tokens, {"token": None, "subsonic_salt": None, "subsonic_token": None})


class M3uTests(unittest.TestCase):
    def _client(self, **kwargs):
        return core.ApiClient(
            "https://music.example.com",
            "a b+c",
            "secret",
            token="tok",
            subsonic_salt="abc123",
            subsonic_token="deadbeef",
            **kwargs,
        )

    def test_stream_url_uses_subsonic_token_auth(self):
        api = self._client()
        url = api.stream_url("song/1 +?")
        parts = urlsplit(url)
        self.assertEqual(parts.path, "/rest/stream")
        q = parse_qs(parts.query)
        self.assertEqual(q["id"], ["song/1 +?"])
        self.assertEqual(q["u"], ["a b+c"])
        self.assertEqual(q["t"], ["deadbeef"])
        self.assertEqual(q["s"], ["abc123"])
        self.assertEqual(q["format"], ["raw"])
        self.assertEqual(q["c"], ["nd3u"])
        self.assertEqual(q["v"], ["1.16.1"])

    def test_stream_url_computes_md5_when_salt_missing(self):
        api = core.ApiClient("https://music.example.com", "user", "pa ss")
        q = parse_qs(urlsplit(api.stream_url("x")).query)
        salt = q["s"][0]
        self.assertEqual(q["t"][0], _md5("pa ss" + salt))

    def test_build_m3u(self):
        api = self._client()
        album = {"id": "al1", "name": "Test Album", "albumArtist": "Artist X"}
        tracks = [
            {"id": "s1", "title": "First", "artist": "Artist X", "duration": 146.83},
            {"id": "s2", "title": "Second\nLine", "artist": "Guest", "duration": "61.2"},
            {"id": "s3", "title": "No Duration"},
            {"title": "No id"},
            {"id": "s4", "title": "Third", "artist": "Artist X", "duration": None},
        ]
        text = core.build_m3u(album, tracks, api)
        lines = text.splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(lines[1], "#PLAYLIST:Test Album")
        self.assertEqual(lines[2], "#EXTINF:147,Artist X - First")
        self.assertTrue(lines[3].startswith("https://music.example.com/rest/stream?"))
        self.assertEqual(lines[4], "#EXTINF:61,Guest - Second Line")
        self.assertEqual(lines[6], "#EXTINF:0,Artist X - No Duration")
        self.assertEqual(lines[8], "#EXTINF:0,Artist X - Third")
        self.assertEqual(len(lines), 10)
        self.assertTrue(text.endswith("\n"))

    def test_write_m3u_file(self):
        album = {"id": "al1", "name": 'A/B:C*D?"E<F>G|H', "albumArtist": "Artist / X"}
        with tempfile.TemporaryDirectory() as tmp:
            drops = Path(tmp) / "drops"
            path = core.write_m3u_file(album, "#EXTM3U\n", drops)
            self.assertEqual(path.parent, drops)
            self.assertEqual(path.name, "Artist _ X - A_B_C_D_E_F_G_H.m3u")
            self.assertEqual(path.read_text(encoding="utf-8"), "#EXTM3U\n")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(drops.stat().st_mode), 0o700)
            # Deterministic overwrite
            path2 = core.write_m3u_file(album, "#EXTM3U\n#new\n", drops)
            self.assertEqual(path, path2)
            self.assertEqual(path.read_text(encoding="utf-8"), "#EXTM3U\n#new\n")
            self.assertEqual([p.name for p in drops.iterdir()], [path.name])

    def test_album_helpers(self):
        self.assertEqual(core.album_artist({"albumArtist": " A ", "artist": "B"}), "A")
        self.assertEqual(core.album_artist({}), "Unknown Artist")
        self.assertEqual(core.album_name({"name": ""}), "Untitled Album")
        self.assertEqual(core.album_year({"maxYear": 0, "minYear": 1999}), "1999")
        self.assertEqual(core.album_year({"date": "2001-02-03"}), "2001")
        text = core.album_search_text(
            {"name": "Deltarune", "albumArtist": "Toby Fox", "maxYear": 2026, "genres": [{"name": "Game"}]}
        )
        self.assertIn("toby fox", text)
        self.assertIn("game", text)
        self.assertEqual(core.format_duration(146.83), "147")
        self.assertEqual(core.format_duration("bad"), "0")

    def test_playlist_helpers(self):
        self.assertEqual(core.playlist_name({"name": " Mix "}), "Mix")
        self.assertEqual(core.playlist_name({}), "Untitled Playlist")
        self.assertEqual(core.playlist_owner({"ownerName": "alice"}), "alice")
        self.assertEqual(core.playlist_owner({"owner": "bob"}), "bob")
        self.assertEqual(core.playlist_owner({}), "")
        self.assertEqual(core.playlist_track_count({"songCount": 12}), 12)
        self.assertEqual(core.playlist_track_count({"songCount": "bad", "tracks": [{}, {}]}), 2)
        self.assertEqual(core.playlist_track_count({}), 0)
        text = core.playlist_search_text(
            {"name": "Road Trip", "comment": "Driving songs", "ownerName": "tester"}
        )
        self.assertIn("road trip", text)
        self.assertIn("driving", text)
        self.assertIn("tester", text)
        self.assertEqual(core.playlist_m3u_filename({"name": 'A/B:C*D?"E'}), "A_B_C_D_E.m3u")
        self.assertEqual(core.playlist_m3u_filename({}), "Untitled Playlist.m3u")
        self.assertNotEqual(
            core.cover_cache_key({"id": "same"}, kind="album"),
            core.cover_cache_key({"id": "same"}, kind="playlist"),
        )

    def test_build_playlist_m3u_and_file(self):
        api = self._client()
        playlist = {"id": "pl1", "name": "Road\nTrip", "ownerName": "tester"}
        tracks = [
            {"id": "s1", "title": "First", "artist": "Artist X", "duration": 100},
            {"id": "s2", "title": "Second", "albumArtist": "Album Artist", "duration": "20.4"},
            {"title": "No id"},
            {"id": "s1", "title": "First", "artist": "Artist X", "duration": 100},
        ]
        text = core.build_playlist_m3u(playlist, tracks, api)
        lines = text.splitlines()
        self.assertEqual(lines[0], "#EXTM3U")
        self.assertEqual(lines[1], "#PLAYLIST:Road Trip")
        self.assertEqual(lines[2], "#EXTINF:100,Artist X - First")
        self.assertEqual(lines[4], "#EXTINF:20,Album Artist - Second")
        self.assertEqual(lines[6], "#EXTINF:100,Artist X - First")
        self.assertEqual(len(lines), 8)
        self.assertTrue(all("/rest/stream?" in line for line in lines[3::2]))

        with tempfile.TemporaryDirectory() as tmp:
            drops = Path(tmp) / "drops"
            path = core.write_playlist_m3u_file(playlist, text, drops)
            self.assertEqual(path.name, "Road Trip.m3u")
            self.assertEqual(path.read_text(encoding="utf-8"), text)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(drops.stat().st_mode), 0o700)

    def test_normalize_playlist_track(self):
        native = core.normalize_playlist_track(
            {"id": "4", "mediaFileId": "mf-1", "title": "Song", "artist": "Artist"}
        )
        self.assertEqual(native["id"], "mf-1")
        self.assertEqual(native["mediaFileId"], "mf-1")
        self.assertEqual(native["playlistTrackId"], "4")
        subsonic = core.normalize_playlist_track({"id": "mf-2", "title": "Other"})
        self.assertEqual(subsonic["id"], "mf-2")
        self.assertNotIn("playlistTrackId", subsonic)
        nested = core.normalize_playlist_track(
            {"id": "5", "mediaFile": {"id": "mf-3", "title": "Nested"}}
        )
        self.assertEqual(nested["id"], "mf-3")
        self.assertEqual(nested["title"], "Nested")


class ApiClientTests(unittest.TestCase):
    def test_login_and_paginated_albums(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(mock_srv.url, mock_srv.username, mock_srv.password)
            with mock.patch.object(core, "ALBUM_PAGE_SIZE", 2):
                albums = api.get_albums()
            self.assertEqual([a["id"] for a in albums], [f"al{i}" for i in range(5)])
            self.assertEqual(mock_srv.login_calls, 1)
            # Requested pages: 0-2, 2-4, 4-6
            self.assertEqual([r["_start"][0] for r in mock_srv.album_requests], ["0", "2", "4"])
            self.assertTrue(all(r["_sort"] == ["artist"] for r in mock_srv.album_requests))
            tokens = api.export_tokens()
            self.assertEqual(tokens["token"], mock_srv.valid_token)
            self.assertEqual(tokens["subsonicToken"], _md5(mock_srv.password + tokens["subsonicSalt"]))

    def test_invalid_login_raises_auth_error_and_does_not_retry(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(mock_srv.url, mock_srv.username, "wrong")
            with self.assertRaises(core.AuthError) as ctx:
                api.get_albums()
            self.assertIn("Invalid username or password", str(ctx.exception))
            self.assertEqual(mock_srv.login_calls, 1)

    def test_expired_token_relogins_once(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token="expired",
                subsonic_salt="oldsalt",
                subsonic_token="oldtoken",
            )
            albums = api.get_albums()
            self.assertEqual(len(albums), 5)
            self.assertEqual(mock_srv.login_calls, 1)
            self.assertEqual(api.export_tokens()["token"], mock_srv.valid_token)

    def test_cached_token_avoids_login(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token="def",
            )
            self.assertEqual(len(api.get_albums()), 5)
            self.assertEqual(mock_srv.login_calls, 0)

    def test_tracks_pagination_and_filter(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token="def",
            )
            with mock.patch.object(core, "SONG_PAGE_SIZE", 2):
                tracks = api.get_album_tracks("al1")
            self.assertEqual([t["id"] for t in tracks], [f"sg{i}" for i in range(5)])
            self.assertEqual([r["_start"][0] for r in mock_srv.song_requests], ["0", "2", "4"])
            self.assertTrue(all(r["album_id"] == ["al1"] for r in mock_srv.song_requests))
            self.assertTrue(all(r["_sort"] == ["album"] for r in mock_srv.song_requests))

    def test_get_album(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token="def",
            )
            album = api.get_album("al2")
            self.assertEqual(album["name"], "Album 2")
            with self.assertRaises(core.ApiError) as ctx:
                api.get_album("missing")
            self.assertEqual(ctx.exception.status, 404)

    def test_playlists_pagination_tracks_and_duplicates(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token="def",
            )
            with mock.patch.object(core, "PLAYLIST_PAGE_SIZE", 2):
                playlists = api.get_playlists()
            self.assertEqual([p["id"] for p in playlists], ["pl3", "pl2", "pl1"])
            self.assertEqual([r["_start"][0] for r in mock_srv.playlist_requests], ["0", "2"])
            self.assertTrue(all(r["_sort"] == ["name"] for r in mock_srv.playlist_requests))

            playlist = api.get_playlist("pl1")
            self.assertEqual(playlist["name"], "Road Trip")
            with self.assertRaises(core.ApiError) as ctx:
                api.get_playlist("missing")
            self.assertEqual(ctx.exception.status, 404)

            with mock.patch.object(core, "SONG_PAGE_SIZE", 2):
                tracks = api.get_playlist_tracks("pl1")
            self.assertEqual([t["id"] for t in tracks], ["sg0", "sga", "sg0"])
            self.assertEqual([t["mediaFileId"] for t in tracks], ["sg0", "sga", "sg0"])
            self.assertEqual(tracks[0]["playlistTrackId"], "1")
            self.assertEqual([r["_start"][0] for r in mock_srv.playlist_track_requests], ["0", "2"])
            self.assertTrue(all(r["_sort"] == ["id"] for r in mock_srv.playlist_track_requests))
            self.assertEqual(api.get_playlist_tracks("pl2"), [])
            with self.assertRaises(core.ApiError) as ctx:
                api.get_playlist_tracks("missing")
            self.assertEqual(ctx.exception.status, 404)

    def test_playlist_cover_url_and_bytes(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token=_md5(mock_srv.password + "abc123"),
            )
            playlist = {"id": "pl1", "imageHash": "h456", "name": "x"}
            url = api.cover_url(playlist, size=300, kind="playlist")
            q = parse_qs(urlsplit(url).query)
            self.assertEqual(q["id"], ["pl-pl1_h456"])
            self.assertEqual(q["size"], ["300"])
            self.assertEqual(q["square"], ["true"])
            self.assertEqual(api.cover_bytes(playlist, kind="playlist"), b"PNG:pl-pl1_h456")
            url2 = api.cover_url({"id": "pl2"}, kind="playlist")
            self.assertEqual(parse_qs(urlsplit(url2).query)["id"], ["pl-pl2"])

    def test_cover_url_and_bytes(self):
        with MockNavidrome() as mock_srv:
            api = core.ApiClient(
                mock_srv.url,
                mock_srv.username,
                mock_srv.password,
                token=mock_srv.valid_token,
                subsonic_salt="abc123",
                subsonic_token=_md5(mock_srv.password + "abc123"),
            )
            album = {"id": "al1", "imageHash": "h123", "name": "x"}
            url = api.cover_url(album, size=300)
            q = parse_qs(urlsplit(url).query)
            self.assertEqual(q["id"], ["al-al1_h123"])
            self.assertEqual(q["size"], ["300"])
            self.assertEqual(q["square"], ["true"])
            self.assertEqual(q["u"], [mock_srv.username])
            self.assertEqual(api.cover_bytes(album), b"PNG:al-al1_h123")
            # No imageHash -> no underscore suffix
            url2 = api.cover_url({"id": "al2"})
            self.assertEqual(parse_qs(urlsplit(url2).query)["id"], ["al-al2"])

            mock_srv.cover_missing = True
            with self.assertRaises(core.ApiError) as ctx:
                api.cover_bytes(album)
            self.assertEqual(ctx.exception.status, 404)

            mock_srv.cover_missing = False
            mock_srv.cover_json_error = True
            with self.assertRaises(core.ApiError):
                api.cover_bytes(album)


class ShareTests(unittest.TestCase):
    def _api(self, mock_srv):
        return core.ApiClient(
            mock_srv.url,
            mock_srv.username,
            mock_srv.password,
            token=mock_srv.valid_token,
            subsonic_salt="abc123",
            subsonic_token=_md5(mock_srv.password + "abc123"),
        )

    def test_share_expiry_and_ttl_helpers(self):
        param, epoch = core.share_expiry(2.0, now=1_700_000_000.0)
        self.assertEqual(epoch, 1_700_007_200.0)
        self.assertEqual(param, "1700007200000")
        self.assertEqual(core.share_ttl_hours({}), core.DEFAULT_SHARE_TTL_HOURS)
        self.assertEqual(core.share_ttl_hours({"ND3U_SHARE_TTL_HOURS": "12"}), 12.0)
        self.assertEqual(core.share_ttl_hours({"ND3U_SHARE_TTL_HOURS": "-1"}), core.DEFAULT_SHARE_TTL_HOURS)
        self.assertEqual(core.share_ttl_hours({"ND3U_SHARE_TTL_HOURS": "nope"}), core.DEFAULT_SHARE_TTL_HOURS)

    def test_tracked_shares_roundtrip_and_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nd3u" / "shares.json"
            shares = [{"id": "sh1", "album_id": "al1", "expires_at": 123.0, "url": "https://x/public/sh1"}]
            core.save_tracked_shares(shares, path)
            self.assertEqual(core.load_tracked_shares(path), shares)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(core.load_tracked_shares(path), [])
            path.write_text('{"not": "a list"}', encoding="utf-8")
            self.assertEqual(core.load_tracked_shares(path), [])
            self.assertEqual(core.load_tracked_shares(Path(tmp) / "missing.json"), [])

    def test_create_fetch_and_delete_share(self):
        with MockNavidrome() as mock_srv:
            api = self._api(mock_srv)
            share = api.create_share(
                "al1", description="Artist 1 - Album 1", expires="2030-01-01T00:00:00Z", downloadable=False
            )
            self.assertEqual(share["id"], "sh1")
            self.assertEqual(share["url"], f"{mock_srv.url}/public/sh1")
            self.assertEqual(share["description"], "Artist 1 - Album 1")
            self.assertEqual(share["expires"], "2030-01-01T00:00:00Z")
            self.assertFalse(share["downloadable"])
            self.assertEqual(share["album_id"], "al1")

            text = api.fetch_share_m3u(share["url"])
            self.assertTrue(text.startswith("#EXTM3U\n#PLAYLIST:Artist 1 - Album 1\n"))
            self.assertIn(f"{mock_srv.url}/public/s/sh1-token", text)
            self.assertEqual(mock_srv.share_m3u_requests, ["sh1"])

            api.delete_share("sh1")
            self.assertEqual(mock_srv.shares, {})
            with self.assertRaises(core.ApiError) as ctx:
                api.fetch_share_m3u(share["url"])
            self.assertEqual(ctx.exception.status, 404)
            with self.assertRaises(core.ApiError) as ctx:
                api.delete_share("sh1")
            self.assertEqual(ctx.exception.code, 70)

    def test_sharing_disabled_and_errors(self):
        with MockNavidrome() as mock_srv:
            mock_srv.sharing_disabled = True
            api = self._api(mock_srv)
            with self.assertRaises(core.ApiError) as ctx:
                api.create_share("al1", description="x")
            self.assertEqual(ctx.exception.status, 501)
            self.assertIn("disabled", str(ctx.exception).lower())

            mock_srv.sharing_disabled = False
            with self.assertRaises(core.ApiError) as ctx:
                api.create_share("missing", description="x")
            self.assertEqual(ctx.exception.code, 70)

    def test_fetch_share_m3u_rejects_non_m3u(self):
        with MockNavidrome() as mock_srv:
            api = self._api(mock_srv)
            with mock.patch.object(api, "_get_bytes", return_value=(b"<html>nope</html>", {}, 200)):
                with self.assertRaises(core.ApiError):
                    api.fetch_share_m3u(f"{mock_srv.url}/public/nope")

    def test_create_share_accepts_playlist_id(self):
        with MockNavidrome() as mock_srv:
            api = self._api(mock_srv)
            share = api.create_share("pl1", description="Road Trip", downloadable=False)
            self.assertEqual(share["album_id"], "pl1")
            text = api.fetch_share_m3u(share["url"])
            self.assertIn("#EXTM3U", text)


if __name__ == "__main__":
    unittest.main()
