# discography

Builds (or refreshes) one private Spotify playlist containing an artist's entire
album + single discography, newest release first, with each release's tracks in
their original disc/track order. Optionally starts playback on the Spotify
desktop app running on this Ubuntu machine.

```bash
discography "Cece & Co"            # build / refresh the playlist
discography "Cece & Co" --play     # ...and start playing it
discography --dry-run "Cece & Co"  # show what would be added, write nothing
discography "https://open.spotify.com/artist/0TnOYISbd1XYRBk9myaseg"
discography "spotify:artist:0TnOYISbd1XYRBk9myaseg"
```

## Why the script looks the way it does

Spotify's February 2026 Web API changes removed several routes that old
tutorials (and older `spotipy` helpers) still use. This script calls the 2026
routes directly with `requests` and uses `spotipy` only for OAuth:

| Purpose | Current 2026 route | Limit |
|---|---|---|
| Search artist | `GET /search` | `limit` max **10** (default 5) |
| List releases | `GET /artists/{id}/albums` | `limit` max **10**, `include_groups=album,single` |
| List album tracks | `GET /albums/{id}/tracks` | `limit` max 50 |
| Create playlist | `POST /me/playlists` | — |
| Replace playlist items | `PUT /playlists/{id}/items` | **100 URIs** per request |
| Append playlist items | `POST /playlists/{id}/items` | **100 URIs** per request |
| Devices | `GET /me/player/devices` | — |
| Transfer / play | `PUT /me/player`, `PUT /me/player/play?device_id=` | — |

Removed routes it never touches: `POST /users/{id}/playlists`,
`POST|PUT|GET|DELETE /playlists/{id}/tracks`, `GET /artists/{id}/top-tracks`,
`GET /tracks|/albums|/artists` (batch fetches).

Release handling:

* Releases are deduplicated by normalized title + release date, so clean /
  explicit / regional variants collapse to one entry. When duplicates tie, the
  version with the most tracks wins (so deluxe beats standard if same date).
* Releases sort by `release_date` descending (`YYYY`, `YYYY-MM`, and
  `YYYY-MM-DD` are all handled).
* Tracks inside a release sort by `disc_number`, then `track_number`.
* Playlists are capped at 10,000 items; the script truncates with a warning.

---

## 1. Create the Spotify Developer app

1. Open <https://developer.spotify.com/dashboard> and log in with the Spotify
   account you want the playlist on.
2. **Create app**:
   * **App name / description**: anything, e.g. `discography`.
   * **Redirect URI**: `http://127.0.0.1:8888/callback`
     *Use `127.0.0.1`, not `localhost` — Spotify deprecated `localhost`
     redirect URIs and `spotipy` warns about them.*
   * **Which API/SDKs**: Web API.
3. **Settings** → copy the **Client ID** and **Client secret**.
4. **User Management** → make sure your Spotify account is listed (Development
   Mode apps allow at most 5 users; the owner account is normally included).

**Verification**

* The app's Redirect URI reads exactly `http://127.0.0.1:8888/callback`.
* Your Client ID is 32 hex characters.
* Development Mode requires the app owner to have an active **Spotify Premium**
  subscription. Playback via the Web API also requires Premium.

## 2. Create the Python environment (Ubuntu)

Ubuntu marks its system Python as externally managed (PEP 668), so `pip install`
outside a venv fails with `externally-managed-environment`. Use a venv:

```bash
sudo apt update
sudo apt install -y python3-venv          # provides ensurepip for python3.12
python3 -m venv ~/discography/.venv
~/discography/.venv/bin/python -m pip install --upgrade pip
~/discography/.venv/bin/pip install -r ~/discography/requirements.txt
```

**Verification**

```bash
~/discography/.venv/bin/python -c "import sys, spotipy, requests; print(sys.prefix); print(spotipy.__version__, requests.__version__)"
```

Expected: a path ending in `~/discography/.venv`, then `2.26.0 2.31.0` (or newer
requests). If `python3 -m venv` says `ensurepip is not available`, the
`python3-venv` package did not install — rerun the `apt` line.

## 3. Store your credentials

```bash
mkdir -p ~/.config/discography
cat > ~/.config/discography/credentials <<'EOF'
SPOTIFY_CLIENT_ID=paste_your_client_id
SPOTIFY_CLIENT_SECRET=paste_your_client_secret
SPOTIFY_REDIRECT_URI=http://127.0.0.1:8888/callback
EOF
chmod 600 ~/.config/discography/credentials
```

Environment variables (`SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`,
`SPOTIFY_REDIRECT_URI`) override the file if you prefer.

**Verification**

```bash
stat -c '%a %n' ~/.config/discography/credentials   # expect: 600 ...
~/discography/.venv/bin/python ~/discography/discography.py --help
```

## 4. Authorize once

```bash
~/discography/.venv/bin/python ~/discography/discography.py --login
```

Your browser opens Spotify's consent screen. Log in, click **Agree**, and the
local callback server on `127.0.0.1:8888` catches the redirect.

**Verification**

```bash
ls -l ~/.cache/discography/token.json               # exists, mode 600
```

The token is cached, so later runs do not open a browser. Spotify refresh
tokens now expire after **6 months**; when that happens the script tells you to
run `--login` again.

## 5. Run it

```bash
# Inspect without writing anything:
discography --dry-run "Cece & Co"

# Build/refresh the private "Discography Queue" playlist:
discography "Cece & Co"

# Build and start playback on the Ubuntu Spotify desktop app:
discography "Cece & Co" --play

# Use a different reusable playlist name:
discography "Cece & Co" --playlist "Work Discography"
```

The first run creates a private playlist named `Discography Queue`; every later
run **replaces** its contents (`PUT /playlists/{id}/items` for the first 100,
then `POST` in batches of 100). Your sidebar keeps exactly one playlist.

For `--play`, the script lists Spotify Connect devices, prefers a `computer`
device (the Linux desktop app), transfers playback there if it is idle, and
starts the playlist at track 1.

## 6. Shell alias

This was appended to `~/.bashrc`:

```bash
# discography: newest-first Spotify discography playlist
alias discography='$HOME/discography/.venv/bin/python $HOME/discography/discography.py'
```

Load it in the current terminal and verify:

```bash
source ~/.bashrc
discography --help
```

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Missing SPOTIFY_CLIENT_ID` | Credentials file missing or empty; redo step 3. |
| Browser shows `INVALID_CLIENT: Invalid redirect URI` | Redirect URI in the dashboard does not exactly match `http://127.0.0.1:8888/callback` (scheme, port, path, no trailing slash). |
| `invalid_grant` | Refresh token expired (6 months) or was revoked; run `discography --login`. |
| HTTP 403 on playlist write | Playlist is public (the script creates private), you are not the owner, or required scopes were not granted. Run `--login` and re-consent. |
| HTTP 429 with `QUOTA_EXCEEDED` | Development Mode quota is shared across all Client IDs on your developer account; wait for the window to reset. |
| `No Spotify Connect device found` | Open the Spotify desktop app on Ubuntu, press play once, then rerun with `--play`. The desktop app must be visible as a Connect device. |
| Playback 403/404 | Playback requires Premium, and the app owner must have Premium in Development Mode. |
| `externally-managed-environment` from pip | You are installing outside the venv; use `~/discography/.venv/bin/pip`. |
| Some releases missing | `include_groups=album,single` intentionally excludes `appears_on` and `compilation`, per the requested scope. |

## Files

* `~/discography/discography.py` — the CLI.
* `~/discography/requirements.txt` — pinned dependencies.
* `~/discography/.venv/` — virtual environment.
* `~/.config/discography/credentials` — Client ID/secret (mode 600).
* `~/.cache/discography/token.json` — OAuth token cache (mode 600).
