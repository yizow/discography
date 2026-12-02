#!/usr/bin/env python3
"""
discography - build a newest-first Spotify discography playlist.

Uses Spotify's current (post-Feb-2026) Web API routes directly:
  * GET  /search                          (limit max 10)
  * GET  /artists/{id}/albums             (include_groups=album,single, limit max 10)
  * GET  /albums/{id}/tracks              (limit max 50)
  * POST /me/playlists
  * PUT  /playlists/{id}/items            (replace, max 100 uris)
  * POST /playlists/{id}/items            (append, max 100 uris)
  * GET  /me/player/devices
  * PUT  /me/player                       (transfer playback)
  * PUT  /me/player/play?device_id=...

spotipy is used only for OAuth token handling (SpotifyOAuth/CacheFileHandler),
never for the HTTP calls themselves, so none of the deprecated helper routes
(/tracks, /users/{id}/playlists) can sneak in.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import requests
from spotipy.exceptions import SpotifyOauthError
from spotipy.oauth2 import CacheFileHandler, SpotifyOAuth

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------

API_BASE = "https://api.spotify.com/v1"
VERSION = "1.0.0"

DEFAULT_PLAYLIST = "Discography Queue"
DEFAULT_REDIRECT = "http://127.0.0.1:8888/callback"

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "discography"
CONFIG_FILE = CONFIG_DIR / "credentials"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "discography"
TOKEN_FILE = CACHE_DIR / "token.json"

SCOPES = " ".join(
    [
        "playlist-read-private",
        "playlist-modify-private",
        "playlist-modify-public",
        "user-read-playback-state",
        "user-modify-playback-state",
    ]
)

SEARCH_LIMIT = 10      # 2026 maximum for GET /search
ALBUM_PAGE = 10        # 2026 maximum for GET /artists/{id}/albums
TRACK_PAGE = 50        # maximum for GET /albums/{id}/tracks
PLAYLIST_PAGE = 50     # maximum for GET /me/playlists
BATCH = 100            # maximum uris per playlist write
MAX_PLAYLIST_ITEMS = 10_000

# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class UserError(RuntimeError):
    """A problem the user can fix (bad input, no device, expired login)."""


class SpotifyAPIError(RuntimeError):
    def __init__(self, method: str, url: str, status: int, message: str):
        self.status = status
        self.message = message
        super().__init__(f"{method} {url} -> HTTP {status}: {message}")


# --------------------------------------------------------------------------
# Config + OAuth
# --------------------------------------------------------------------------


def load_config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if CONFIG_FILE.is_file():
        for raw in CONFIG_FILE.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            cfg[key.strip()] = value

    # Environment variables win, so you can override without editing the file.
    for key in ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REDIRECT_URI"):
        if os.environ.get(key):
            cfg[key] = os.environ[key]
    return cfg


class TokenProvider:
    def __init__(self, cfg: dict[str, str]):
        client_id = cfg.get("SPOTIFY_CLIENT_ID", "").strip()
        client_secret = cfg.get("SPOTIFY_CLIENT_SECRET", "").strip()
        redirect_uri = cfg.get("SPOTIFY_REDIRECT_URI", DEFAULT_REDIRECT).strip() or DEFAULT_REDIRECT

        missing = [
            name
            for name, value in (
                ("SPOTIFY_CLIENT_ID", client_id),
                ("SPOTIFY_CLIENT_SECRET", client_secret),
            )
            if not value
        ]
        if missing:
            raise UserError(
                f"Missing {', '.join(missing)}.\n"
                f"Create {CONFIG_FILE} with:\n"
                "  SPOTIFY_CLIENT_ID=your_client_id\n"
                "  SPOTIFY_CLIENT_SECRET=your_client_secret\n"
                f"  SPOTIFY_REDIRECT_URI={DEFAULT_REDIRECT}\n"
                "then run: chmod 600 " + str(CONFIG_FILE)
            )

        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(CACHE_DIR, 0o700)
        except OSError:
            pass

        self.redirect_uri = redirect_uri
        self.auth = SpotifyOAuth(
            client_id=client_id,
            client_secret=client_secret,
            redirect_uri=redirect_uri,
            scope=SCOPES,
            cache_handler=CacheFileHandler(cache_path=str(TOKEN_FILE)),
            open_browser=True,
        )
        self._token: str | None = None
        self._expires_at: float = 0.0

    def _store(self, token_info: dict[str, Any]) -> str:
        self._token = token_info["access_token"]
        self._expires_at = float(token_info.get("expires_at") or time.time() + 3600)
        return self._token

    def _refresh(self, refresh_token: str) -> dict[str, Any]:
        try:
            return self.auth.refresh_access_token(refresh_token)
        except SpotifyOauthError as exc:
            if "invalid_grant" in str(exc).lower():
                raise UserError(
                    "Your Spotify refresh token is no longer valid "
                    "(refresh tokens expire after 6 months). "
                    "Run: discography --login"
                ) from exc
            raise

    def _interactive_login(self) -> str:
        print("Spotify authorization required.", file=sys.stderr)
        print("If your browser does not open, paste this URL into it:", file=sys.stderr)
        print(f"  {self.auth.get_authorize_url()}", file=sys.stderr)
        self.auth.get_access_token(as_dict=False)  # runs the local callback server
        cached = self.auth.cache_handler.get_cached_token()
        if not cached:
            raise UserError("Authorization did not produce a token. Please rerun `discography --login`.")
        return self._store(cached)

    def get(self, force: bool = False) -> str:
        now = time.time()
        if not force and self._token and now < self._expires_at - 60:
            return self._token

        cached = self.auth.cache_handler.get_cached_token()

        if cached and cached.get("refresh_token") and force:
            return self._store(self._refresh(cached["refresh_token"]))

        if cached and not force:
            try:
                # Checks scopes, refreshes if expired, returns None on scope mismatch.
                validated = self.auth.validate_token(cached)
            except SpotifyOauthError as exc:
                if "invalid_grant" in str(exc).lower():
                    raise UserError(
                        "Your Spotify refresh token is no longer valid "
                        "(refresh tokens expire after 6 months). "
                        "Run: discography --login"
                    ) from exc
                raise
            if validated is not None:
                return self._store(validated)

        # No usable cache: interactive authorization.
        return self._interactive_login()

    def login(self) -> None:
        TOKEN_FILE.unlink(missing_ok=True)
        self._token = None
        self._expires_at = 0.0
        print(f"Redirect URI: {self.redirect_uri}", file=sys.stderr)
        self._interactive_login()
        print(f"Authorized. Token cached at {TOKEN_FILE}", file=sys.stderr)

# --------------------------------------------------------------------------
# HTTP client (raw requests, current endpoints only)
# --------------------------------------------------------------------------


class SpotifyClient:
    def __init__(self, tokens: TokenProvider, verbose: bool = False):
        self.tokens = tokens
        self.verbose = verbose
        self.session = requests.Session()
        self.session.headers["User-Agent"] = f"discography/{VERSION} (local CLI)"

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        expected: tuple[int, ...] = (200, 201, 204),
        retries: int = 4,
    ) -> Any:
        url = path if path.startswith("http") else API_BASE + path
        attempt = 0
        auth_retry = True

        while True:
            token = self.tokens.get()
            response = self.session.request(
                method,
                url,
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=30,
            )

            if response.status_code == 401 and auth_retry:
                auth_retry = False
                self.tokens.get(force=True)
                continue

            if response.status_code == 429 and attempt < retries:
                retry_after = response.headers.get("Retry-After", "")
                delay = float(retry_after) if retry_after.isdigit() else float(2**attempt)
                reason = ""
                try:
                    reason = response.json().get("reason", "")
                except ValueError:
                    pass
                if reason == "QUOTA_EXCEEDED":
                    raise UserError(
                        "Spotify Development Mode quota exhausted for this developer account. "
                        "Wait for the quota window to reset (quota is shared across all your Client IDs)."
                    )
                time.sleep(min(delay, 30))
                attempt += 1
                continue

            if 500 <= response.status_code < 600 and attempt < retries:
                time.sleep(2**attempt)
                attempt += 1
                continue

            if response.status_code not in expected:
                message = response.text[:400]
                try:
                    payload = response.json()
                    err = payload.get("error")
                    if isinstance(err, dict):
                        message = err.get("message") or message
                    elif isinstance(err, str):
                        message = err
                    elif payload.get("message"):
                        message = payload["message"]
                except ValueError:
                    pass
                hint = ""
                if response.status_code == 403:
                    hint = " (check scopes, playlist ownership, and Premium status)"
                elif response.status_code == 404:
                    hint = " (nothing found at this endpoint - check the ID)"
                raise SpotifyAPIError(method, url, response.status_code, message + hint)

            if not response.content:
                return None
            try:
                return response.json()
            except ValueError:
                return None

    # ---- endpoints -------------------------------------------------------

    def me(self) -> dict[str, Any]:
        return self.request("GET", "/me")

    def get_artist(self, artist_id: str) -> dict[str, Any]:
        return self.request("GET", f"/artists/{artist_id}")

    def search_artists(self, query: str) -> dict[str, Any]:
        return self.request(
            "GET",
            "/search",
            params={"q": query, "type": "artist", "limit": SEARCH_LIMIT},
        )

    def artist_albums(self, artist_id: str) -> list[dict[str, Any]]:
        albums: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self.request(
                "GET",
                f"/artists/{artist_id}/albums",
                params={
                    "include_groups": "album,single",
                    "limit": ALBUM_PAGE,
                    "offset": offset,
                },
            )
            items = page.get("items") or []
            albums.extend(items)
            offset += len(items)
            if not page.get("next") or not items:
                break
            if offset >= int(page.get("total") or 0):
                break
        return albums

    def album_tracks(self, album_id: str) -> list[dict[str, Any]]:
        tracks: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self.request(
                "GET",
                f"/albums/{album_id}/tracks",
                params={"limit": TRACK_PAGE, "offset": offset},
            )
            items = page.get("items") or []
            tracks.extend(items)
            offset += len(items)
            if not page.get("next") or not items:
                break
        return tracks

    def find_playlist(self, name: str, owner_id: str) -> dict[str, Any] | None:
        offset = 0
        while True:
            page = self.request(
                "GET",
                "/me/playlists",
                params={"limit": PLAYLIST_PAGE, "offset": offset},
            )
            items = page.get("items") or []
            for playlist in items:
                owner = (playlist.get("owner") or {}).get("id")
                if playlist.get("name") == name and owner == owner_id:
                    return playlist
            offset += len(items)
            if not page.get("next") or not items:
                return None

    def create_playlist(self, name: str, description: str) -> dict[str, Any]:
        return self.request(
            "POST",
            "/me/playlists",
            body={"name": name, "public": False, "description": description},
            expected=(201,),
        )

    def replace_playlist_items(self, playlist_id: str, uris: list[str]) -> None:
        """Replace all items (PUT, max 100), then append the remainder (POST, max 100)."""
        first, rest = uris[:BATCH], uris[BATCH:]
        self.request("PUT", f"/playlists/{playlist_id}/items", body={"uris": first})
        for start in range(0, len(rest), BATCH):
            self.request(
                "POST",
                f"/playlists/{playlist_id}/items",
                body={"uris": rest[start : start + BATCH]},
                expected=(201,),
            )

    def devices(self) -> dict[str, Any]:
        return self.request("GET", "/me/player/devices")

    def transfer_playback(self, device_id: str) -> None:
        self.request(
            "PUT",
            "/me/player",
            body={"device_ids": [device_id], "play": False},
            expected=(200, 204),
        )

    def set_shuffle(self, device_id: str, enabled: bool) -> None:
        self.request(
            "PUT",
            "/me/player/shuffle",
            params={
                "state": "true" if enabled else "false",
                "device_id": device_id,
            },
            expected=(200, 204),
        )

    def play_context(self, device_id: str, context_uri: str) -> None:
        self.request(
            "PUT",
            "/me/player/play",
            params={"device_id": device_id},
            body={"context_uri": context_uri, "offset": {"position": 0}},
            expected=(200, 204),
        )

# --------------------------------------------------------------------------
# Artist / release logic
# --------------------------------------------------------------------------

_ARTIST_URI_RE = re.compile(r"spotify:artist:([A-Za-z0-9]{22})")
_ARTIST_URL_RE = re.compile(
    r"open\.spotify\.com/(?:intl-[A-Za-z-]+/)?artist/([A-Za-z0-9]{22})"
)
_BARE_ID_RE = re.compile(r"^[A-Za-z0-9]{22}$")


def parse_artist_ref(value: str) -> str | None:
    value = value.strip()
    for pattern in (_ARTIST_URI_RE, _ARTIST_URL_RE):
        match = pattern.search(value)
        if match:
            return match.group(1)
    if _BARE_ID_RE.match(value):
        return value
    return None


def resolve_artist(client: SpotifyClient, query: str) -> dict[str, Any]:
    artist_id = parse_artist_ref(query)
    if artist_id:
        return client.get_artist(artist_id)

    data = client.search_artists(query)
    items = ((data or {}).get("artists") or {}).get("items") or []
    if not items:
        raise UserError(f'No artist found for "{query}". Try a Spotify artist URL instead.')

    exact = [a for a in items if (a.get("name") or "").casefold() == query.casefold()]
    chosen = exact[0] if exact else items[0]
    if not exact and len(items) > 1:
        print(
            f'Multiple matches; using "{chosen.get("name")}" ({chosen.get("id")}).',
            file=sys.stderr,
        )
        for other in items[1:6]:
            print(f'  other match: {other.get("name")}  {other.get("id")}', file=sys.stderr)
        print("Tip: pass the Spotify URL for an exact match.", file=sys.stderr)
    return chosen


@dataclass(frozen=True)
class Release:
    id: str
    name: str
    release_date: str
    precision: str
    album_type: str
    total_tracks: int

    @property
    def date_key(self) -> tuple[int, int, int]:
        parts = [int(p) for p in self.release_date.split("-") if p.isdigit()]
        year = parts[0] if parts else 0
        month = parts[1] if len(parts) > 1 else 0
        day = parts[2] if len(parts) > 2 else 0
        return (year, month, day)


def to_release(album: dict[str, Any]) -> Release:
    return Release(
        id=album["id"],
        name=album.get("name") or "",
        release_date=album.get("release_date") or "",
        precision=album.get("release_date_precision") or "",
        album_type=album.get("album_type") or "",
        total_tracks=int(album.get("total_tracks") or 0),
    )


_QUALIFIERS = (
    "deluxe",
    "explicit",
    "clean",
    "remaster",
    "remastered",
    "bonus",
    "expanded",
    "special edition",
    "anniversary",
    "reissue",
    "international",
    "edition",
    "version",
)
_BRACKET_RE = re.compile(r"[\(\[\{]([^)\]\}]*)[\)\]\}]")
_DASH_QUALIFIER_RE = re.compile(
    r"\s+[-–—]\s+(?:deluxe|explicit|clean|remaster(?:ed)?|bonus|expanded|"
    r"special edition|anniversary edition).*$"
)
_REGION_RE = re.compile(r"^(?:[a-z]{2}|international|intl)(?:\s+(?:version|edition))?$")


def normalize_title(name: str) -> str:
    """Fold a release title for duplicate detection (clean/explicit/regional variants)."""
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii")
    text = text.casefold()

    def strip_bracket(match: re.Match[str]) -> str:
        inner = " ".join(match.group(1).split()).casefold()
        if not inner:
            return " "
        if _REGION_RE.match(inner):
            return " "
        if any(word in inner for word in _QUALIFIERS):
            return " "
        return match.group(0)

    text = _BRACKET_RE.sub(strip_bracket, text)
    text = _DASH_QUALIFIER_RE.sub("", text)
    return re.sub(r"[^a-z0-9]+", "", text)


def rank_release(release: Release) -> tuple[int, int]:
    return (release.total_tracks, 1 if release.album_type == "album" else 0)


def dedupe_releases(releases: list[Release]) -> list[Release]:
    """Keep one release per (normalized title, release date); prefer the fullest version."""
    best: dict[tuple[str, tuple[int, int, int]], Release] = {}
    for release in releases:
        key = (normalize_title(release.name), release.date_key)
        current = best.get(key)
        if current is None or rank_release(release) > rank_release(current):
            best[key] = release
    return list(best.values())


def sort_releases(releases: list[Release]) -> list[Release]:
    """Newest first. Ties are alphabetical for determinism."""
    ordered = sorted(releases, key=lambda r: (r.name.casefold(), r.id))
    ordered.sort(key=lambda r: r.date_key, reverse=True)
    return ordered


def collect_tracks(
    client: SpotifyClient, releases: list[Release], verbose: bool = False
) -> tuple[list[str], dict[str, int]]:
    uris: list[str] = []
    per_release: dict[str, int] = {}

    for index, release in enumerate(releases, start=1):
        try:
            tracks = client.album_tracks(release.id)
        except SpotifyAPIError as exc:
            if exc.status in (403, 404):
                print(
                    f"  skipping {release.name} ({release.release_date}): {exc.message}",
                    file=sys.stderr,
                )
                per_release[release.id] = 0
                continue
            raise

        tracks.sort(
            key=lambda t: (
                int(t.get("disc_number") or 1),
                int(t.get("track_number") or 0),
            )
        )
        count = 0
        for track in tracks:
            uri = track.get("uri")
            if not uri or track.get("is_local"):
                continue
            uris.append(uri)
            count += 1
        per_release[release.id] = count

        if verbose and (index % 10 == 0 or index == len(releases)):
            print(
                f"  ... {index}/{len(releases)} releases, {len(uris)} tracks",
                file=sys.stderr,
            )
            time.sleep(0.05)  # be polite to the Development Mode quota

    return uris, per_release


def _shuffle_off(client: SpotifyClient, device_id: str) -> bool:
    """Turn shuffle off; return False only for device/state errors we can ignore."""
    try:
        client.set_shuffle(device_id, False)
        return True
    except SpotifyAPIError as exc:
        if exc.status in (403, 404):
            return False
        raise


def _now_playing_uri(client: SpotifyClient) -> str | None:
    state = client.request("GET", "/me/player")
    if not state:
        return None
    return (state.get("item") or {}).get("uri")


def start_playback(client: SpotifyClient, playlist_id: str, first_uri: str | None = None) -> None:
    devices = (client.devices() or {}).get("devices") or []
    usable = [d for d in devices if d.get("id") and not d.get("is_restricted")]
    if not usable:
        raise UserError(
            "No Spotify Connect device found. Open the Spotify desktop app on Ubuntu, "
            "press play once, then rerun with --play."
        )

    computers = [d for d in usable if (d.get("type") or "").lower() == "computer"]
    pool = computers or usable
    target = next((d for d in pool if d.get("is_active")), None) or pool[0]

    if not target.get("is_active"):
        client.transfer_playback(target["id"])
        time.sleep(0.5)

    context = f"spotify:playlist:{playlist_id}"

    # The player can serve a cached copy of a playlist that was just replaced.
    # Give Spotify a moment, start it, then verify the first track and retry.
    time.sleep(0.8)

    # Spotify may reset shuffle when a new context starts, and Player API calls
    # have no guaranteed ordering. Turn it off before, then re-assert after.
    shuffle_ok = _shuffle_off(client, target["id"])
    client.play_context(target["id"], context)
    time.sleep(1.0)

    if first_uri:
        matched = False
        for attempt in range(3):
            if _now_playing_uri(client) == first_uri:
                matched = True
                break
            if attempt < 2:
                time.sleep(0.8)
                client.play_context(target["id"], context)
                time.sleep(0.8)
        if not matched:
            print(
                "Warning: Spotify is playing a stale snapshot of the playlist. "
                "Pause/play once in the app, or rerun with --play.",
                file=sys.stderr,
            )

    shuffle_ok = _shuffle_off(client, target["id"]) or shuffle_ok

    if not shuffle_ok:
        print(
            "Warning: could not turn shuffle off; playback may be shuffled. "
            "Turn shuffle off in the Spotify app, then rerun with --play.",
            file=sys.stderr,
        )
    print(f'Playing on {target.get("name")} ({target.get("type")}), shuffle off.')


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="discography",
        description="Build a Spotify playlist of an artist's full discography, newest first.",
    )
    parser.add_argument(
        "artist",
        nargs="?",
        help="Artist name, https://open.spotify.com/artist/... URL, or spotify:artist:... URI",
    )
    parser.add_argument(
        "--playlist",
        default=DEFAULT_PLAYLIST,
        metavar="NAME",
        help=f"Reusable playlist name (default: {DEFAULT_PLAYLIST!r})",
    )
    parser.add_argument(
        "--play",
        action="store_true",
        help="Start playback on the active Spotify desktop device after updating (shuffle off, from the top)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and display the discography without writing to Spotify",
    )
    parser.add_argument(
        "--login",
        action="store_true",
        help="Force a fresh Spotify authorization (clears the cached token)",
    )
    parser.add_argument("--version", action="version", version=f"discography {VERSION}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.login and not args.artist:
        parser.error("an artist name, URL, or URI is required (or use --login)")

    try:
        cfg = load_config()
        tokens = TokenProvider(cfg)

        if args.login:
            tokens.login()
            return 0

        client = SpotifyClient(tokens, verbose=True)
        me = client.me()
        artist = resolve_artist(client, args.artist)
        artist_name = artist.get("name") or args.artist
        print(f'Artist: {artist_name} ({artist.get("id")})', file=sys.stderr)

        print("Fetching releases...", file=sys.stderr)
        albums = client.artist_albums(artist["id"])
        releases = sort_releases(dedupe_releases([to_release(a) for a in albums]))
        print(
            f"  {len(albums)} releases returned, {len(releases)} after dedupe",
            file=sys.stderr,
        )
        if not releases:
            raise UserError(f"No albums or singles found for {artist_name}.")

        print("Fetching tracks...", file=sys.stderr)
        uris, per_release = collect_tracks(client, releases, verbose=True)

        if len(uris) > MAX_PLAYLIST_ITEMS:
            print(
                f"Warning: discography has {len(uris)} tracks; Spotify playlists hold "
                f"at most {MAX_PLAYLIST_ITEMS}. Truncating.",
                file=sys.stderr,
            )
            uris = uris[:MAX_PLAYLIST_ITEMS]

        if args.dry_run:
            for release in releases:
                print(
                    f'  {release.release_date:>10}  {release.name}  '
                    f'[{release.album_type or "?"}, {per_release.get(release.id, 0)} tracks]'
                )
            print(f"Dry run: {len(releases)} releases, {len(uris)} tracks; nothing written.")
            return 0

        if not uris:
            raise UserError("No playable tracks found, so the playlist was left unchanged.")

        description = (
            f"Newest-first discography: {artist_name} | "
            f"{len(releases)} releases | {len(uris)} tracks | "
            f"updated {date.today().isoformat()}"
        )[:300]

        playlist = client.find_playlist(args.playlist, me["id"])
        if playlist:
            print(f'Updating playlist "{args.playlist}" ({playlist["id"]})...', file=sys.stderr)
        else:
            print(f'Creating playlist "{args.playlist}"...', file=sys.stderr)
            playlist = client.create_playlist(args.playlist, description)

        client.replace_playlist_items(playlist["id"], uris)
        url = (playlist.get("external_urls") or {}).get("spotify") or (
            f"https://open.spotify.com/playlist/{playlist['id']}"
        )
        print(
            f'Done: "{args.playlist}" now has {len(uris)} tracks from '
            f'{len(releases)} releases (newest first).'
        )
        print(url)

        if args.play:
            start_playback(client, playlist["id"], uris[0])

        return 0

    except UserError as exc:
        print(f"discography: {exc}", file=sys.stderr)
        return 1
    except SpotifyAPIError as exc:
        print(f"discography: {exc}", file=sys.stderr)
        return 1
    except SpotifyOauthError as exc:
        print(f"discography: Spotify authorization failed: {exc}", file=sys.stderr)
        print("Check that the Redirect URI in your app matches exactly.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ndiscog: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
