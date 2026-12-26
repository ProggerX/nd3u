# nd3u

> [!WARNING]
> **AI vibecoded slop.** This was built largely by an AI coding agent, has not
> been reviewed line-by-line or security-audited, and stores Navidrome
> credentials in a plaintext `config.json` (mode `600`). Private M3U links embed
> reusable streaming tokens; public share links are bearer links until they
> expire. Use at your own risk. Read [VIBECODED.md](VIBECODED.md).

A small rofi-style Navidrome album and playlist picker for Wayland.

- On Wayland it opens as a **layer-shell popup** (centered, undecorated, keyboard-grabbed).
- Type to search; albums and Navidrome-side playlists are combined in one compact cover grid (playlists first, then albums).
- **Drag a cover into a music player** to drop a playable `.m3u`.
- **Click an album/playlist or press Enter** to copy the M3U text to the clipboard and close the popup (or print it to stdout with `--stdout`).
- **Share** checkbox: copy/drop a public Navidrome share M3U instead of a private token URL.
- Logging in / server settings use a **regular window**, not the popup.
- Credentials are saved on first launch to `$XDG_CONFIG_HOME/nd3u/config.json` with mode `600`.

## Nix

The repository is a flake with a packaged app, dev shell, and formatter:

```sh
nix run github:ProggerX/nd3u              # run the picker
nix build github:ProggerX/nd3u            # ./result/bin/nd3u
nix profile install github:ProggerX/nd3u  # install into your profile
nix develop github:ProggerX/nd3u          # dev shell from the flake
```

From a checkout, the same commands work without the GitHub reference
(`nix build`, `nix run`, `nix develop`). For a NixOS or home-manager
configuration, add `github:ProggerX/nd3u` as a flake input and install
`nd3u.packages.${pkgs.stdenv.hostPlatform.system}.default`.

The packaged `nd3u` wrapper bundles Python/PyGObject, GTK4, libadwaita,
gtk4-layer-shell, GSettings schemas, the Adwaita/GTK icon themes, SVG and WebP
gdk-pixbuf loaders, `fzf` for `--cli`, and `wl-clipboard` / `xclip` / `xsel`
for clipboard copies.

`shell.nix` still works for legacy `nix-shell`:

```sh
nix-shell --run ./nd3u
```

## Run

First launch opens a regular “Connect to Navidrome” window. After a successful login the layer-shell album popup opens.

Outside Nix you need Python 3 with PyGObject, GTK 4, libadwaita, gdk-pixbuf, and (on Wayland) gtk4-layer-shell with its typelib installed; `--cli` also needs `fzf`. Copying uses `wl-copy` (wl-clipboard) on Wayland, and `xclip` / `xsel` on X11 (on Wayland with XWayland nd3u writes both clipboards).

## Using the popup

- Start typing to filter both albums (artist / album / year / genre) and playlists (name / comment / owner) in the same search. Typing works even when the grid has keyboard focus.
- Playlist cards are labeled `Playlist · N tracks`, show the playlist owner in their tooltip, and use the playlist's Navidrome cover art when available.
- `Down` moves focus to the grid; arrow keys navigate; `Enter` copies the selected album/playlist M3U.
- While typing in the search line, `Enter` copies the first/top matching album/playlist.
- Clicking an album/playlist copies its M3U and closes the popup.
- **Drag a cover onto mpv, VLC, Audacious, QMMP, Elisa, Rhythmbox, etc.** The drop offers the playlist as a file URI, a URI list, `audio/x-mpegurl`, and plain text, so both file-list and raw-text targets work. Dropped playlist files are named after the Navidrome playlist.
- `Esc` closes the popup, `Ctrl+Q` quits, `F5` reloads albums and playlists, `Ctrl+F` focuses the search line, `Ctrl+,` opens the regular server-settings window.
- The **Share** checkbox in the search row switches the copy/drag payload to a public share M3U (albums and playlists).

On first launch (or with `--configure`) the picker is not shown; only the regular settings window is used.

If layer-shell is unavailable (or `--window` is passed), the picker falls back to an undecorated normal window.

## The M3U is actually playable

Navidrome's own playlist export writes server-side paths like `/music/Artist/Album/01.flac`, which only make sense on the server. With **Share unchecked**, `nd3u` instead generates:

```m3u
#EXTM3U
#PLAYLIST:Album Name
#EXTINF:330,Artist - Track
https://music.example.com/rest/stream?id=<songId>&u=<user>&t=<subsonicToken>&s=<salt>&v=1.16.1&c=nd3u&f=json&format=raw
```

The Subsonic token/salt is derived from the saved password, so any player that can reach the Navidrome server can stream the playlist without extra headers. `format=raw` requests the original files.

When a drag starts (or click/Enter is used), nd3u:

1. Fetches the album's tracks with `GET /api/song?album_id=<id>&_sort=album&_order=ASC`, or the playlist's tracks with `GET /api/playlist/<id>/tracks?_sort=id&_order=ASC` (preserving order and duplicate songs), or creates/reuses a share when Share is checked.
2. Drag: writes the M3U to `$XDG_CACHE_HOME/nd3u/drops/<Artist> - <Album>.m3u` for albums or `<Playlist>.m3u` for playlists with mode `600` (cache directory `700`) and drags that file. Click/Enter: copies the M3U text to the clipboard.
3. Closes the popup after a successful click/Enter copy.

The M3U `#PLAYLIST:` title uses the album or playlist name. Because private stream URLs contain a reusable Subsonic token, treat generated private `.m3u` files and clipboard contents as secrets. They are overwritten on the next drag/copy of the same album/playlist; changing the Navidrome password invalidates old URLs. Drop files older than 14 days are pruned.

Tested with `mpv` reading generated private playlists and streaming the FLAC files directly; share M3Us were verified by fetching `<share_url>/m3u` and streaming the signed public FLAC URL.

## Sharing

Checking **Share** changes the behavior for the next click/Enter/drag only; merely opening the popup, typing, hovering or checking the box does not create a share.

- `POST`/`GET /rest/createShare` (Subsonic API) creates a share for the album or playlist with `downloadable=false` and an explicit `expires` value in Unix milliseconds, which Navidrome honours.
- nd3u fetches `<share_url>/m3u` from the URL returned by the server (Navidrome 0.65 returns `https://<host>/share/<id>`; other versions may return `/public/<id>`). That M3U contains signed public stream URLs such as `/share/s/<token>` (or `/public/s/<token>`) that work without Navidrome credentials until the share expires.
- That public M3U is what gets copied or dropped.
- Shares created by nd3u live for `ND3U_SHARE_TTL_HOURS` hours (default `168` = 7 days).
- Created shares are tracked in `$XDG_CACHE_HOME/nd3u/shares.json` (mode `600`). On the next popup launch, expired tracked shares are deleted with `deleteShare` and removed from the file.
- Within one popup session, the same album or playlist reuses its existing share (so repeated drags/clicks do not create duplicates).

Navidrome does not garbage-collect expired shares itself; their links stop working when they expire, but their database rows remain until deleted. nd3u cleans up its own tracked expired shares on later launches. If you never run nd3u again, those rows stay in Navidrome's database until removed manually. If sharing is disabled on the server, Share actions fail with a toast and the popup stays open.

## Files

| Path | Purpose |
| --- | --- |
| `nd3u` | Executable: GTK4/Adwaita album/playlist UI + CLI helper modes |
| `nd3u_core.py` | Navidrome REST/Subsonic client, config, share tracking, M3U generation (stdlib only) |
| `flake.nix` | Flake outputs: package, app, check, dev shell, formatter |
| `package.nix` | Packaged `nd3u` with wrapped GTK4/PyGObject runtime |
| `shell.nix` | Dev/runtime environment for NixOS: GTK, Adwaita, layer shell, clipboard, WebP, GSettings schemas |
| `VIBECODED.md` | AI vibecoded slop warning and security footguns |
| `tests/test_core.py` | Stdlib unit tests with a mock Navidrome REST server |

### Config

Default path: `$XDG_CONFIG_HOME/nd3u/config.json` (usually `~/.config/nd3u/config.json`), mode `600`:

```json
{
  "version": 1,
  "server": "https://music.example.com",
  "username": "your-user",
  "password": "your-password",
  "token": "<native API JWT>",
  "subsonicSalt": "<salt>",
  "subsonicToken": "<md5(password + salt)>"
}
```

The JWT and Subsonic token are cached to avoid logging in on every popup open; if the JWT expires it is renewed with the saved username/password and written back.

Environment overrides (also used by tests): `ND3U_SERVER`, `ND3U_USERNAME`, `ND3U_PASSWORD`, plus `ND3U_CONFIG`, `ND3U_CACHE`, `ND3U_SHARE_TTL_HOURS`, `ND3U_LAYER_SHELL=0`, `ND3U_DEBUG=1`.
If all three credentials are supplied via env with no config file, the first run logs in, saves the config, and opens the picker directly.

Cover art is cached in `$XDG_CACHE_HOME/nd3u/covers/`.

### REST calls used

- `POST /auth/login` — native API JWT + Subsonic salt/token.
- `GET /api/album?_start=…&_end=…&_sort=artist&_order=ASC` — album grid (paginated, `X-Total-Count`).
- `GET /api/song?album_id=…&_sort=album&_order=ASC` — tracks in disc/track order.
- `GET /api/playlist?_start=…&_end=…&_sort=name&_order=ASC` — Navidrome playlists (paginated, `X-Total-Count`).
- `GET /api/playlist/<id>` — playlist metadata (used by CLI helpers).
- `GET /api/playlist/<id>/tracks?_start=…&_end=…&_sort=id&_order=ASC` — playlist tracks in playlist order, mapping `mediaFileId` to stream song ids and preserving duplicates.
- `GET /rest/getCoverArt?id=al-<albumId>[_<imageHash>]&size=300&square=true&…` — album cover art; `pl-<playlistId>[_<imageHash>]` for playlist cover art when the server supports it.
- `GET /rest/stream?id=<songId>&format=raw&…` — URLs embedded in private M3Us.
- `GET /rest/createShare`, `GET /rest/deleteShare` — share lifecycle when Share is checked.
- `GET <share_url>/m3u` — public share M3U (no authentication).

## Performance notes

Python + GTK startup has a fixed cost (roughly a second or two under `nix-shell`), but the rest was tightened:

- Cover art is downloaded by 12 worker threads and decoded down to 2× the tile size (`216px`), even when the server returns 1024px WebP originals.
- Album and playlist lists are fetched concurrently once; playlists usually arrive first and are shown while albums continue loading, and repeated runs reuse the disk cover cache.
- Track lists for the first 18 visible albums/playlists (and up to 6 top search matches after a 180 ms debounce) are prefetched in the background, so drags and click/Enter copies usually avoid waiting for a synchronous network request.
- Private copies/drags use cached track lists; Share actions necessarily wait for `createShare` + share-M3U fetch on first use per album/playlist per session.

## CLI helper modes

No GUI needed; uses the saved config/env:

```sh
./nd3u --list-albums
./nd3u --print-m3u <ALBUM_ID> | mpv --playlist=-
./nd3u --list-playlists
./nd3u --print-playlist-m3u <PLAYLIST_ID> | mpv --playlist=-
./nd3u --configure          # open the regular server-settings window
./nd3u --window             # force a normal picker window

./nd3u --stdout             # print the picked M3U to stdout on Enter/click
./nd3u --cli                # use fzf in the terminal instead of the GTK GUI
./nd3u --cli --playlists    # pick from Navidrome playlists instead of albums
./nd3u --cli --stdout | mpv --playlist=-   # fzf picker piped to a player
./nd3u --cli --playlists --stdout | mpv --playlist=-
```

## Tests

```sh
python3 -m unittest discover -s tests -v
```
