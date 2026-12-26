# AI Vibecoded Slop Warning

**This repository is AI vibecoded slop.**

`nd3u` was built largely by an AI coding agent from conversational prompts. It
has not been reviewed line-by-line by a human and has not been security-audited.
Treat it as a toy that happens to work for its author, not as production
software.

Specific footguns:

- **Plaintext Navidrome credentials.** When settings are saved, your server URL,
  username, password, and cached API/Subsonic tokens are stored in
  `$XDG_CONFIG_HOME/nd3u/config.json` with mode `600`. There is no OS keyring
  integration.
- **Reusable streaming tokens in M3Us.** Private playlist URLs embed a Subsonic
  token and salt derived from your password. Anything copied to the clipboard
  or dropped from the cover grid can be used to stream from your Navidrome
  server until the password changes.
- **Drop files and cache state are secrets too.** Generated `.m3u` files live
  under `$XDG_CACHE_HOME/nd3u/drops/` (directory `700`, files `600`), and share
  tracking lives in `$XDG_CACHE_HOME/nd3u/shares.json` (mode `600`). Old drop
  files are pruned after 14 days, but nothing securely wipes them.
- **Public share links.** With **Share** checked, clicking or dragging creates a
  public Navidrome share (default TTL: 7 days) and copies or drops its public
  M3U. Anyone with that link can stream the shared album or playlist until it
  expires. Expired shares are only deleted from Navidrome when `nd3u` runs
  again later; until then the expired rows remain in Navidrome's database.
- **Talks to whatever server you configure.** Album, playlist, track, cover,
  share, and streaming requests go to the configured Navidrome URL. The client
  accepts both `http://` and `https://`, so don't point it at a server or
  network you don't trust.
- **Tests are not a proof.** The stdlib unit tests exercise the core against a
  local mock Navidrome server. They do not cover the GTK UI or every Navidrome
  version/configuration, and passing tests means very little.

No warranty. Use at your own risk. If you plan to run this on an untrusted
machine or expose it to untrusted input, read the code first, sandbox it, and
prefer a real secret store over the plaintext config.
