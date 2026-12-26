"""Core logic for nd3u: Navidrome REST client, config, and M3U generation.

This module has no GTK imports so it can be used by the CLI helpers and tests
without a display or GI environment.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Iterable

APP_NAME = "nd3u"
APP_VERSION = "0.1.0"
USER_AGENT = f"{APP_NAME}/{APP_VERSION}"
REQUEST_TIMEOUT = 20.0

ALBUM_PAGE_SIZE = 500
PLAYLIST_PAGE_SIZE = 500
SONG_PAGE_SIZE = 500
DEFAULT_COVER_SIZE = 300
SUBSONIC_VERSION = "1.16.1"
SUBSONIC_CLIENT = "nd3u"
DEFAULT_SHARE_TTL_HOURS = 168.0

CONFIG_VERSION = 1
CREDENTIAL_KEYS = ("server", "username", "password")


class Nd3uError(Exception):
    """Base exception for nd3u."""


class ConfigError(Nd3uError):
    """Config file could not be read or parsed."""


class AuthError(Nd3uError):
    """Navidrome rejected the credentials or is rate limiting logins."""


class ApiError(Nd3uError):
    """A request to the Navidrome API failed."""

    def __init__(self, message: str, status: int | None = None, code: int | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


def _debug(*args: Any) -> None:
    if os.environ.get("ND3U_DEBUG"):
        print("[nd3u]", *args, file=__import__("sys").stderr)


# ---------------------------------------------------------------------------
# Config and paths


def default_config_path(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("ND3U_CONFIG")
    if override:
        return Path(override).expanduser()
    base = Path(env.get("XDG_CONFIG_HOME") or (Path.home() / ".config")).expanduser()
    return base / APP_NAME / "config.json"


def default_cache_dir(env: dict[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    override = env.get("ND3U_CACHE")
    if override:
        return Path(override).expanduser()
    base = Path(env.get("XDG_CACHE_HOME") or (Path.home() / ".cache")).expanduser()
    return base / APP_NAME


def ensure_private_dir(path: Path, mode: int = 0o700) -> None:
    """Create a directory (and parents) and make sure it is owner-only."""
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def atomic_write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    """Write bytes atomically, creating the file with the given permissions."""
    ensure_private_dir(path.parent)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        try:
            os.fchmod(fd, mode)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as fh:
            fd = -1
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load the config JSON. Returns {} if it does not exist yet."""
    path = default_config_path() if path is None else path
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"Could not read config file {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Config file {path} is not valid JSON: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config file {path} must contain a JSON object.")
    return data


def save_config(config: dict[str, Any], path: Path | None = None) -> Path:
    """Persist config JSON with mode 0600 and an owner-only directory."""
    path = default_config_path() if path is None else path
    payload = json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    atomic_write_bytes(path, payload.encode("utf-8"), mode=0o600)
    return path


def normalize_server(value: str) -> str:
    """Normalize a Navidrome base URL entered by the user."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("Server URL is required.")
    if "://" not in raw:
        raw = "https://" + raw
    parts = urllib.parse.urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        raise ValueError("Server URL must start with http:// or https://.")
    if not parts.netloc:
        raise ValueError("Server URL is missing a host name.")
    if parts.query or parts.fragment:
        raise ValueError("Server URL must not contain a query string or fragment.")
    path = parts.path.rstrip("/")
    # People often paste the web UI URL (.../app/); the API lives at the root.
    if path.endswith("/app"):
        path = path[:-4]
    return urllib.parse.urlunsplit((parts.scheme.lower(), parts.netloc, path, "", ""))


def resolve_env_credentials(
    config: dict[str, Any], env: dict[str, str] | None = None
) -> tuple[dict[str, str], bool]:
    """Merge stored credentials with ND3U_* environment overrides.

    Returns (credentials, env_overrode). Credentials may be incomplete (empty
    strings for missing values).
    """
    env = os.environ if env is None else env
    creds: dict[str, str] = {}
    overrode = False
    mapping = {
        "server": "ND3U_SERVER",
        "username": "ND3U_USERNAME",
        "password": "ND3U_PASSWORD",
    }
    for key, env_name in mapping.items():
        env_value = env.get(env_name)
        stored_value = config.get(key)
        stored = stored_value if isinstance(stored_value, str) else ""
        if env_value:
            creds[key] = env_value
            if env_value != stored:
                overrode = True
        else:
            creds[key] = stored
    return creds, overrode


def credentials_complete(creds: dict[str, str]) -> bool:
    return all(isinstance(creds.get(k), str) and creds.get(k) for k in CREDENTIAL_KEYS)


def config_from_session(api: "ApiClient") -> dict[str, Any]:
    """Build a config dict from a logged-in ApiClient."""
    cfg: dict[str, Any] = {
        "version": CONFIG_VERSION,
        "server": api.server,
        "username": api.username,
        "password": api.password,
    }
    cfg.update(api.export_tokens())
    return cfg


def stored_credentials_complete(config: dict[str, Any]) -> bool:
    return all(isinstance(config.get(k), str) and config.get(k) for k in CREDENTIAL_KEYS)


def tokens_for_credentials(
    config: dict[str, Any], server: str, username: str, password: str
) -> dict[str, str] | None:
    """Return cached tokens only if stored credentials match exactly.

    Returns None when the stored credentials are missing or different, in
    which case the caller must log in and must not reuse or persist tokens
    over the stored config.
    """
    if not stored_credentials_complete(config):
        return None
    try:
        stored_server = normalize_server(config["server"])
    except ValueError:
        return None
    if (
        stored_server != server
        or config.get("username") != username
        or config.get("password") != password
    ):
        return None
    return {
        "token": config.get("token") if isinstance(config.get("token"), str) else None,
        "subsonic_salt": config.get("subsonicSalt")
        if isinstance(config.get("subsonicSalt"), str)
        else None,
        "subsonic_token": config.get("subsonicToken")
        if isinstance(config.get("subsonicToken"), str)
        else None,
    }


# ---------------------------------------------------------------------------
# Small helpers


def _md5_hex(value: str) -> str:
    try:
        return hashlib.md5(value.encode("utf-8"), usedforsecurity=False).hexdigest()
    except TypeError:  # pragma: no cover - very old Python
        return hashlib.md5(value.encode("utf-8")).hexdigest()


def clean_line(value: Any) -> str:
    """Make a value safe to place on a single M3U line."""
    if value is None:
        return ""
    text = str(value)
    text = re.sub(r"[\r\n]+", " ", text)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()


def format_duration(value: Any) -> str:
    """Format a duration in seconds like Navidrome's Go %.f formatting."""
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return "0"
    if seconds != seconds or seconds in (float("inf"), float("-inf")):
        return "0"
    if seconds < 0:
        seconds = 0.0
    return f"{seconds:.0f}"


def album_artist(album: dict[str, Any]) -> str:
    for key in ("albumArtist", "artist", "displayAlbumArtist", "displayArtist"):
        value = album.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "Unknown Artist"


def album_name(album: dict[str, Any]) -> str:
    value = album.get("name")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "Untitled Album"


def album_year(album: dict[str, Any]) -> str:
    for key in ("maxYear", "minYear", "year"):
        value = album.get(key)
        try:
            year = int(value)
        except (TypeError, ValueError):
            continue
        if year > 0:
            return str(year)
    date = album.get("date")
    if isinstance(date, str) and len(date) >= 4 and date[:4].isdigit():
        return date[:4]
    return ""


def album_search_text(album: dict[str, Any]) -> str:
    """Text used for local fuzzy-ish token search in the popup."""
    chunks: list[Any] = [
        album_name(album),
        album_artist(album),
        album.get("albumArtist"),
        album.get("artist"),
        album.get("displayArtist"),
        album.get("displayAlbumArtist"),
        album_year(album),
    ]
    genres = album.get("genres")
    if isinstance(genres, list):
        for genre in genres:
            if isinstance(genre, dict):
                chunks.append(genre.get("name"))
            elif isinstance(genre, str):
                chunks.append(genre)
    genre = album.get("genre")
    if isinstance(genre, str):
        chunks.append(genre)
    return " ".join(str(c) for c in chunks if c is not None).casefold()


def playlist_name(playlist: dict[str, Any]) -> str:
    value = playlist.get("name")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "Untitled Playlist"


def playlist_owner(playlist: dict[str, Any]) -> str:
    for key in ("ownerName", "owner", "username"):
        value = playlist.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def playlist_track_count(playlist: dict[str, Any]) -> int:
    value = playlist.get("songCount")
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = -1
    if count < 0:
        tracks = playlist.get("tracks")
        count = len(tracks) if isinstance(tracks, list) else 0
    return count


def playlist_search_text(playlist: dict[str, Any]) -> str:
    """Text used for local fuzzy-ish token search in the playlist popup view."""
    chunks: list[Any] = [
        playlist_name(playlist),
        playlist.get("comment"),
        playlist.get("ownerName"),
        playlist.get("owner"),
        playlist.get("username"),
    ]
    return " ".join(str(c) for c in chunks if c is not None).casefold()


def sanitize_filename(value: str, fallback: str = "playlist", max_length: int = 140) -> str:
    """Turn arbitrary album/artist text into a safe single filename stem."""
    text = clean_line(value)
    text = re.sub(r'[\\/:*?"<>|]+', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    return text or fallback


def playlist_filename(album: dict[str, Any]) -> str:
    artist = album_artist(album)
    title = album_name(album)
    stem = sanitize_filename(f"{artist} - {title}", fallback="album", max_length=140)
    return f"{stem}.m3u"


def playlist_m3u_filename(playlist: dict[str, Any]) -> str:
    stem = sanitize_filename(playlist_name(playlist), fallback="playlist", max_length=140)
    return f"{stem}.m3u"


def _cover_prefix(kind: str) -> str:
    return {
        "album": "al",
        "playlist": "pl",
        "al": "al",
        "pl": "pl",
    }.get(str(kind), str(kind))


def cover_cache_key(
    item: dict[str, Any], size: int = DEFAULT_COVER_SIZE, *, kind: str = "album"
) -> str:
    image_hash = item.get("imageHash") or ""
    prefix = _cover_prefix(kind)
    if prefix == "al":
        raw = f"{item.get('id', '')}|{image_hash}|{size}"
    else:
        raw = f"{prefix}|{item.get('id', '')}|{image_hash}|{size}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:40]


# ---------------------------------------------------------------------------
# M3U generation


def _build_m3u(
    title: str,
    tracks: Iterable[dict[str, Any]],
    api: "ApiClient",
    fallback_artist: str,
) -> str:
    lines = ["#EXTM3U", f"#PLAYLIST:{clean_line(title)}"]
    for song in tracks:
        if not isinstance(song, dict):
            continue
        song_id = song.get("id")
        if not song_id:
            continue
        artist = clean_line(
            song.get("artist") or song.get("albumArtist") or fallback_artist or "Unknown Artist"
        )
        song_title = clean_line(song.get("title") or "Untitled")
        lines.append(f"#EXTINF:{format_duration(song.get('duration'))},{artist} - {song_title}")
        lines.append(api.stream_url(str(song_id)))
    return "\n".join(lines) + "\n"


def build_m3u(album: dict[str, Any], tracks: Iterable[dict[str, Any]], api: "ApiClient") -> str:
    """Build an Extended M3U with authenticated Navidrome stream URLs."""
    return _build_m3u(album_name(album), tracks, api, album_artist(album))


def build_playlist_m3u(
    playlist: dict[str, Any], tracks: Iterable[dict[str, Any]], api: "ApiClient"
) -> str:
    """Build an Extended M3U for a Navidrome playlist's tracks."""
    return _build_m3u(playlist_name(playlist), tracks, api, "Unknown Artist")


def normalize_playlist_track(track: dict[str, Any]) -> dict[str, Any]:
    """Return a playlist entry as a song-shaped dict with its media file id.

    Navidrome's native playlist track API uses ``id`` for the playlist entry
    position and ``mediaFileId`` for the song id. Subsonic-style entries use
    ``id`` directly. Normalizing here keeps duplicate songs in playlists and
    lets M3U generation use the media file id.
    """
    song = dict(track)
    nested = song.get("mediaFile")
    nested_id = nested.get("id") if isinstance(nested, dict) else None
    if isinstance(nested, dict):
        merged = dict(nested)
        merged.update({key: value for key, value in song.items() if key != "mediaFile"})
        song = merged
    media_id = song.get("mediaFileId")
    if not media_id:
        media_id = song.get("media_file_id")
    if not media_id:
        media_id = song.get("songId")
    if not media_id:
        media_id = nested_id
    if media_id is not None and str(media_id):
        media_id_str = str(media_id)
        old_id = song.get("id")
        if old_id not in (None, "") and str(old_id) != media_id_str:
            song["playlistTrackId"] = old_id
        song["mediaFileId"] = media_id_str
        song["id"] = media_id_str
    elif song.get("id") is not None:
        song["id"] = str(song.get("id"))
    return song


def write_m3u_file(album: dict[str, Any], text: str, drops_dir: Path) -> Path:
    """Write the M3U into the drops directory with owner-only permissions."""
    ensure_private_dir(drops_dir)
    path = drops_dir / playlist_filename(album)
    atomic_write_bytes(path, text.encode("utf-8"), mode=0o600)
    return path


def write_playlist_m3u_file(playlist: dict[str, Any], text: str, drops_dir: Path) -> Path:
    """Write a playlist M3U into the drops directory with owner-only permissions."""
    ensure_private_dir(drops_dir)
    path = drops_dir / playlist_m3u_filename(playlist)
    atomic_write_bytes(path, text.encode("utf-8"), mode=0o600)
    return path


def share_ttl_hours(env: dict[str, str] | None = None) -> float:
    """Lifetime of share links created by nd3u (default 7 days)."""
    env = os.environ if env is None else env
    raw = (env.get("ND3U_SHARE_TTL_HOURS") or "").strip()
    if raw:
        try:
            value = float(raw)
            if value > 0 and value == value and value != float("inf"):
                return value
        except ValueError:
            pass
    return DEFAULT_SHARE_TTL_HOURS


def share_expiry(hours: float, now: float | None = None) -> tuple[str, float]:
    """Return (Subsonic expires parameter, unix epoch) for a share expiry.

    Navidrome's Subsonic createShare expects `expires` as milliseconds since
    the Unix epoch (it parses the value with strconv.ParseInt / time.UnixMilli
    and silently falls back to the default one-year expiry for other formats).
    """
    base = time.time() if now is None else now
    epoch = base + float(hours) * 3600.0
    return str(int(epoch * 1000)), epoch


def shares_state_path(cache_dir: Path | None = None) -> Path:
    base = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    return base / "shares.json"


def load_tracked_shares(path: Path | None = None) -> list[dict[str, Any]]:
    """Load app-created share records used for later cleanup."""
    path = shares_state_path() if path is None else path
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    result: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
            result.append(item)
    return result


def save_tracked_shares(shares: list[dict[str, Any]], path: Path | None = None) -> Path:
    path = shares_state_path() if path is None else path
    payload = json.dumps(shares, ensure_ascii=False, indent=2) + "\n"
    atomic_write_bytes(path, payload.encode("utf-8"), mode=0o600)
    return path


def prune_drop_files(drops_dir: Path, max_age_days: float = 14.0) -> None:
    """Remove old generated M3U files; harmless if the directory is missing."""
    try:
        cutoff = time.time() - max_age_days * 86400.0
        for entry in drops_dir.iterdir():
            if entry.is_file() and entry.suffix.lower() in (".m3u", ".m3u8"):
                try:
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink()
                except OSError:
                    pass
    except OSError:
        pass


# ---------------------------------------------------------------------------
# REST client


class ApiClient:
    """Thread-safe client for Navidrome's native REST API + Subsonic streaming.

    Auth uses POST /auth/login (JWT sent as X-ND-Authorization). Generated M3U
    files use Subsonic token auth URLs so external players can stream without
    headers. Navidrome-side playlists are read via the native /api/playlist
    endpoints alongside /api/album and /api/song.
    """

    def __init__(
        self,
        server: str,
        username: str,
        password: str,
        *,
        token: str | None = None,
        subsonic_salt: str | None = None,
        subsonic_token: str | None = None,
    ) -> None:
        self.server = normalize_server(server)
        self.username = username
        self.password = password
        self._lock = threading.RLock()
        self._token: str | None = token or None
        self._subsonic_salt: str | None = subsonic_salt or None
        self._subsonic_token: str | None = subsonic_token or None
        if not (self._subsonic_salt and self._subsonic_token):
            self._subsonic_salt = None
            self._subsonic_token = None

    # -- auth ---------------------------------------------------------------

    def export_tokens(self) -> dict[str, str]:
        with self._lock:
            salt, stoken = self._ensure_subsonic_locked()
            return {
                "token": self._token or "",
                "subsonicSalt": salt,
                "subsonicToken": stoken,
            }

    def _ensure_subsonic_locked(self) -> tuple[str, str]:
        if not (self._subsonic_salt and self._subsonic_token):
            salt = secrets.token_hex(3)
            self._subsonic_salt = salt
            self._subsonic_token = _md5_hex(self.password + salt)
        return self._subsonic_salt, self._subsonic_token

    def _apply_login_payload(self, payload: dict[str, Any]) -> None:
        token = payload.get("token")
        if not isinstance(token, str) or not token:
            raise AuthError("The server did not return an authentication token.")
        salt = payload.get("subsonicSalt")
        stoken = payload.get("subsonicToken")
        if not isinstance(salt, str) or not salt or not isinstance(stoken, str) or not stoken:
            salt = secrets.token_hex(3)
            stoken = _md5_hex(self.password + salt)
        self._token = token
        self._subsonic_salt = salt
        self._subsonic_token = stoken

    @staticmethod
    def _http_error_message(exc: urllib.error.HTTPError) -> str:
        try:
            raw = exc.read(64 * 1024)
        except Exception:
            raw = b""
        text = raw.decode("utf-8", "replace").strip()
        if text:
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict):
                for key in ("error", "message", "detail"):
                    value = data.get(key)
                    if isinstance(value, str) and value.strip():
                        return value.strip()
            if len(text) <= 300 and "<html" not in text.lower() and "<!doctype" not in text.lower():
                return text
        return str(getattr(exc, "reason", "") or f"HTTP {exc.code}")

    def login(self) -> dict[str, Any]:
        """Log in and replace cached tokens. Raises AuthError/ApiError."""
        body = json.dumps({"username": self.username, "password": self.password}).encode("utf-8")
        req = urllib.request.Request(
            self.server + "/auth/login",
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": USER_AGENT,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            message = self._http_error_message(exc)
            if exc.code == 401:
                raise AuthError("Invalid username or password.") from exc
            if exc.code == 429:
                raise AuthError("Too many login attempts. Wait a minute and try again.") from exc
            raise AuthError(f"Login failed ({exc.code}): {message}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(f"Could not reach {self.server}: {reason}") from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError("The server returned an unexpected login response.") from exc
        if not isinstance(payload, dict):
            raise ApiError("The server returned an unexpected login response.")
        with self._lock:
            self._apply_login_payload(payload)
        _debug("logged in to", self.server)
        return payload

    def _ensure_token(self) -> str:
        with self._lock:
            if self._token:
                return self._token
            self.login()
            assert self._token
            return self._token

    def _relogin(self, failed_token: str | None) -> str:
        with self._lock:
            if self._token and self._token != failed_token:
                return self._token
            self.login()
            assert self._token
            return self._token

    def _get_bytes(self, url: str, *, accept: str = "application/json") -> tuple[bytes, Any, int]:
        req = urllib.request.Request(
            url, headers={"Accept": accept, "User-Agent": USER_AGENT}, method="GET"
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                return resp.read(), resp.headers, resp.status
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(f"Could not reach {self.server}: {reason}") from exc

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> tuple[Any, str | None]:
        url = self.server + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        token = self._ensure_token()
        retried = False
        while True:
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    "X-ND-Authorization": f"Bearer {token}",
                },
                method="GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as resp:
                    raw = resp.read()
                    total = resp.headers.get("X-Total-Count")
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and not retried:
                    token = self._relogin(token)
                    retried = True
                    continue
                message = self._http_error_message(exc)
                if exc.code == 401:
                    raise AuthError("Authentication failed. Check your username and password.") from exc
                raise ApiError(f"{path} failed ({exc.code}): {message}", status=exc.code) from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                reason = getattr(exc, "reason", exc)
                raise ApiError(f"Could not reach {self.server}: {reason}") from exc

            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ApiError(f"{path} returned an unexpected response.") from exc
            return data, total

    def _get_paginated(
        self,
        path: str,
        filters: dict[str, Any],
        *,
        sort: str,
        order: str = "ASC",
        page_size: int,
        dedupe: bool = True,
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        start = 0
        total: int | None = None
        while True:
            params: dict[str, Any] = dict(filters)
            params.update({"_start": start, "_end": start + page_size, "_sort": sort, "_order": order})
            data, total_header = self._get_json(path, params)
            if not isinstance(data, list):
                raise ApiError(f"{path} returned an unexpected response.")
            if total_header is not None:
                try:
                    total = int(total_header)
                except (TypeError, ValueError):
                    total = None
            received = 0
            for item in data:
                if not isinstance(item, dict):
                    continue
                received += 1
                item_id = item.get("id")
                if dedupe and isinstance(item_id, str) and item_id:
                    if item_id in seen:
                        continue
                    seen.add(item_id)
                results.append(item)
            start += received
            if received == 0:
                break
            if total is not None:
                if start >= total:
                    break
            elif received < page_size:
                break
            if start > 2_000_000:  # defensive bound
                break
        return results

    # -- REST endpoints -----------------------------------------------------

    def get_albums(self) -> list[dict[str, Any]]:
        """Fetch every album visible to the user, sorted by album artist."""
        albums = self._get_paginated(
            "/api/album", {}, sort="artist", order="ASC", page_size=ALBUM_PAGE_SIZE
        )
        return [a for a in albums if isinstance(a.get("id"), str) and a["id"]]

    def get_album(self, album_id: str) -> dict[str, Any]:
        ident = urllib.parse.quote(str(album_id), safe="")
        data, _ = self._get_json(f"/api/album/{ident}")
        if not isinstance(data, dict):
            raise ApiError("The server returned an unexpected album response.")
        return data

    def get_album_tracks(self, album_id: str) -> list[dict[str, Any]]:
        """Fetch an album's tracks in disc/track order."""
        tracks = self._get_paginated(
            "/api/song",
            {"album_id": str(album_id)},
            sort="album",
            order="ASC",
            page_size=SONG_PAGE_SIZE,
        )
        return tracks

    def get_playlists(self) -> list[dict[str, Any]]:
        """Fetch every Navidrome playlist visible to the user, sorted by name."""
        playlists = self._get_paginated(
            "/api/playlist", {}, sort="name", order="ASC", page_size=PLAYLIST_PAGE_SIZE
        )
        return [p for p in playlists if isinstance(p.get("id"), str) and p["id"]]

    def get_playlist(self, playlist_id: str) -> dict[str, Any]:
        ident = urllib.parse.quote(str(playlist_id), safe="")
        data, _ = self._get_json(f"/api/playlist/{ident}")
        if not isinstance(data, dict):
            raise ApiError("The server returned an unexpected playlist response.")
        return data

    def get_playlist_tracks(self, playlist_id: str) -> list[dict[str, Any]]:
        """Fetch a playlist's tracks in playlist order as song-shaped dicts."""
        ident = urllib.parse.quote(str(playlist_id), safe="")
        raw_tracks = self._get_paginated(
            f"/api/playlist/{ident}/tracks",
            {},
            sort="id",
            order="ASC",
            page_size=SONG_PAGE_SIZE,
            dedupe=False,
        )
        return [normalize_playlist_track(track) for track in raw_tracks if isinstance(track, dict)]

    # -- Subsonic URLs used by playlists and artwork -------------------------

    def _subsonic_query(self) -> dict[str, str]:
        with self._lock:
            salt, stoken = self._ensure_subsonic_locked()
            return {
                "u": self.username,
                "t": stoken,
                "s": salt,
                "v": SUBSONIC_VERSION,
                "c": SUBSONIC_CLIENT,
                "f": "json",
            }

    def stream_url(self, song_id: str) -> str:
        """Authenticated URL that any M3U player can stream directly."""
        params = self._subsonic_query()
        params["id"] = str(song_id)
        params["format"] = "raw"
        return self.server + "/rest/stream?" + urllib.parse.urlencode(params)

    def cover_url(
        self, item: dict[str, Any], size: int = DEFAULT_COVER_SIZE, *, kind: str = "album"
    ) -> str:
        item_id = item.get("id")
        if not item_id:
            label = "Playlist" if kind in ("playlist", "pl") else "Album"
            raise ValueError(f"{label} is missing an id.")
        prefix = _cover_prefix(kind)
        cover_id = f"{prefix}-{item_id}"
        image_hash = item.get("imageHash")
        if isinstance(image_hash, str) and image_hash:
            cover_id += f"_{image_hash}"
        params = self._subsonic_query()
        params.update({"id": cover_id, "size": str(int(size)), "square": "true"})
        return self.server + "/rest/getCoverArt?" + urllib.parse.urlencode(params)

    def cover_bytes(
        self, item: dict[str, Any], size: int = DEFAULT_COVER_SIZE, *, kind: str = "album"
    ) -> bytes:
        """Download square cover art bytes for an album or playlist."""
        url = self.cover_url(item, size, kind=kind)
        try:
            data, headers, _ = self._get_bytes(url, accept="image/*")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise ApiError("Cover art not found.", status=404) from exc
            message = self._http_error_message(exc)
            raise ApiError(f"Cover art request failed ({exc.code}): {message}", status=exc.code) from exc
        content_type = ""
        try:
            content_type = (headers.get("Content-Type") or "").lower()
        except Exception:
            pass
        if content_type.startswith("application/json"):
            raise ApiError("Server returned an error instead of cover art.")
        if not data:
            raise ApiError("Server returned empty cover art.")
        return data

    # -- Subsonic calls used for sharing ------------------------------------

    def _subsonic_call(
        self, endpoint: str, params: dict[str, Any] | None = None, *, timeout: float = REQUEST_TIMEOUT
    ) -> dict[str, Any]:
        query = self._subsonic_query()
        for key, value in (params or {}).items():
            if value is not None:
                query[key] = str(value)
        url = f"{self.server}/rest/{endpoint}?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}, method="GET"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 501:
                raise ApiError("Sharing is disabled on this server.", status=501) from exc
            message = self._http_error_message(exc)
            raise ApiError(f"{endpoint} failed ({exc.code}): {message}", status=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ApiError(f"Could not reach {self.server}: {reason}") from exc
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError(f"{endpoint} returned an unexpected response.") from exc
        response = payload.get("subsonic-response") if isinstance(payload, dict) else None
        if not isinstance(response, dict):
            raise ApiError(f"{endpoint} returned an unexpected response.")
        if response.get("status") != "ok":
            error = response.get("error") if isinstance(response.get("error"), dict) else {}
            code = error.get("code") if isinstance(error.get("code"), int) else None
            message = error.get("message") if isinstance(error.get("message"), str) else "Request failed."
            if code == 50 or response.get("status") == "failed":
                message = f"Sharing failed: {message}"
            raise ApiError(message, status=code, code=code)
        return response

    def create_share(
        self,
        album_id: str,
        *,
        description: str = "",
        expires: str | None = None,
        downloadable: bool = False,
    ) -> dict[str, Any]:
        """Create a Navidrome share for an album or playlist and return the share record."""
        params: dict[str, Any] = {
            "id": str(album_id),
            "downloadable": "true" if downloadable else "false",
        }
        if description:
            params["description"] = description
        if expires:
            params["expires"] = expires
        response = self._subsonic_call("createShare", params)
        shares = response.get("shares") if isinstance(response.get("shares"), dict) else {}
        entries = shares.get("share")
        if isinstance(entries, dict):
            entries = [entries]
        if not isinstance(entries, list) or not entries or not isinstance(entries[0], dict):
            raise ApiError("Server did not return the created share.")
        share = entries[0]
        if not isinstance(share.get("id"), str) or not share["id"]:
            raise ApiError("Server returned a share without an id.")
        return share

    def delete_share(self, share_id: str) -> None:
        """Delete a share created by this app."""
        self._subsonic_call("deleteShare", {"id": str(share_id)})

    def fetch_share_m3u(self, share_url: str) -> str:
        """Fetch the public M3U of a Navidrome share (no auth required)."""
        url = share_url.rstrip("/") + "/m3u"
        try:
            data, _headers, _status = self._get_bytes(
                url, accept="audio/x-mpegurl, text/plain;q=0.9, */*;q=0.5"
            )
        except urllib.error.HTTPError as exc:
            message = self._http_error_message(exc)
            if exc.code == 410:
                raise ApiError("Share has expired.", status=410) from exc
            if exc.code == 404:
                raise ApiError("Share was not found.", status=404) from exc
            raise ApiError(f"Share M3U request failed ({exc.code}): {message}", status=exc.code) from exc
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError("Share M3U is not valid UTF-8.") from exc
        text = text.lstrip("\ufeff")
        if not text.startswith("#EXTM3U"):
            raise ApiError("Server did not return an M3U playlist for the share.")
        return text
