# discography

Builds (or refreshes) one Spotify playlist containing an artist's entire album + single discography, newest release first, with each release's tracks in their original disc/track order. The same playlist is emptied and refilled on every run. Optionally starts playback on the Spotify desktop app running on this Ubuntu machine.

## Usage

```bash
# Build or refresh the playlist
discography "ARTIST NAME"

# Build and start playback on the desktop app
discography "ARTIST NAME" --play

# Show what would be added without writing anything
discography --dry-run "ARTIST NAME"

# Exact match by URL or URI
discography "https://open.spotify.com/artist/ARTIST_ID"
discography "spotify:artist:ARTIST_ID"
```

## Requirements

- Python 3.12+ with `python3-venv`
- Spotify Premium (Development Mode apps and Web API playback both require it)
- The Spotify desktop app on this machine for `--play`

## Release handling

- Releases are deduplicated by normalized title + release date, so clean/explicit/regional variants collapse to one entry. When duplicates tie, the version with the most tracks wins (so deluxe beats standard if same date).
- Releases sort by `release_date` descending.
- Tracks inside a release sort by `disc_number`, then `track_number`.
- Playlists are capped at 10,000 items; the script truncates with a warning.

## 1. Create the Spotify Developer app

1. Open <https://developer.spotify.com/dashboard> and log in with the Spotify account you want the playlist on.
2. **Create app**:
   - **App name / description**: anything, e.g. `discography`.
   - **Redirect URI**: `http://127.0.0.1:8888/callback` — use `127.0.0.1`, not `localhost`; Spotify deprecated `localhost` redirect URIs and `spotipy` warns about them.
   - **Which API/SDKs**: Web API.
3. **Settings** → copy the **Client ID** and **Client secret**.
4. **User Management** → make sure your Spotify account is listed (Development Mode apps allow at most 5 users; the owner account is normally included).

Development Mode requires the app owner to have an active **Spotify Premium** subscription. Playback via the Web API also requires Premium.

## 2. Create the Python environment (Ubuntu)

Ubuntu marks its system Python as externally managed (PEP 668), so `pip install` outside a venv fails with `externally-managed-environment`. Use a venv:

```bash
sudo apt update
sudo apt install -y python3-venv          # provides ensurepip for python3.12
python3 -m venv ~/discography/.venv
~/discography/.venv/bin/python -m pip install --upgrade pip
~/discography/.venv/bin/pip install -r ~/discography/requirements.txt
```

**Verification**

```bash
~/discography/.venv/bin/python -c "import sys, importlib.metadata as m; print(sys.prefix); print(m.version('spotipy'), m.version('requests'))"
```

Expected: a path ending in `~/discography/.venv`, then `2.26.0 2.34.2` (or newer requests).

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

Environment variables (`SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, `SPOTIFY_REDIRECT_URI`) override the file if you prefer.

## 4. Authorize once

```bash
~/discography/.venv/bin/python ~/discography/discography.py --login
```

Your browser opens the Spotify consent screen. After you click **Agree**, the token is cached at `~/.cache/discography/token.json` (mode 600).

## 5. Run it

```bash
# Inspect without writing anything:
discography --dry-run "ARTIST NAME"

# Build/refresh the "Discography Queue" playlist:
discography "ARTIST NAME"

# Build and start playback on the Ubuntu Spotify desktop app:
discography "ARTIST NAME" --play

# Use a different reusable playlist name:
discography "ARTIST NAME" --playlist "Work Discography"
```

The first run creates a playlist named `Discography Queue`. Every later run **empties and refills that same playlist**, so you always have one playlist instead of one per artist.

For `--play`, the script lists Spotify Connect devices, prefers a `computer` device, transfers playback there if it is idle, turns shuffle off, and starts at the top of the playlist.

## 6. Optional: Shell alias

Add to `~/.bash_aliases`, then run `source ~/.bash_aliases`:

```bash
# discography: newest-first Spotify discography playlist
alias discography='$HOME/discography/.venv/bin/python $HOME/discography/discography.py'
```

## License

MIT — see [LICENSE](LICENSE).
