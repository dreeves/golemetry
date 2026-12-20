# Accounts and optional sharing

## Configure this laptop

Copy `accounts.example.json` to `accounts.json` on a new installation. Leave an existing `accounts.json` in place. Restart `quotidian.py` after editing either local settings file.

The keys under `claude` and `codex` identify refresh routes and local history. Use a unique, stable key for each login. For a new account, use a new key. For a new label, change only `short`.

* Each Claude entry names a dedicated `CLAUDE_CONFIG_DIR` relative to the home directory. Set `org` to `oauthAccount.organizationUuid` in that folder's `.claude.json`. Claude uses the matching profile's `organizationName` unless `short` supplies the pool name. A split pool appends the model designation.
* Each Codex entry names a dedicated `CODEX_HOME` relative to the home directory. Set `account` to `tokens.account_id` from that folder's `auth.json`. Codex uses the workspace name from `account/read` followed by `Codex`. When the workspace has no name, the service key is the label. An explicit `short` replaces the whole label.
* Either provider can have an empty object or several entries. The optional `other` list selects from `Claude Duet`, `Antigravity`, and `GitHub Copilot`. Omitting it selects all three. With no settings file, only those three are configured.

The local refresh, Duet edit and account checks stay on the laptop. Leave port 8765 bound to loopback.

## What gets published

Anyone who knows or guesses a URL can read it. Review the visible row names before enabling uploads. A provider name may identify an organization or person. Set distinct short names as needed.

The laptop sends a JSON snapshot of visible row names, colors, observation times, percentages, quota durations, deadlines, lost percentages, and short-limit status. A failed reader with no windows contributes no rows. An empty upload cannot replace the last page. The receiver builds a read-only dashboard and records each user's history in a separate SQLite database starting at the first upload. Each displayed label identifies one public series. Renaming it starts a new public series.

The receiver never needs local login files, provider error messages, manual dollar amounts, billing details, or token totals. The laptop sends no HTML. Public pages retain graph interaction, ordering and alarms. Each open page reloads every five minutes. If the laptop sleeps, the last page stays available and its reading ages advance.

## Deploy the receiver

1. On a Python 3.11+ host, place `sharing.py`, `quotidiguts.py`, `favicon.svg` and `preview.png` in a private application directory. Run the service there with a persistent, writable `shared/` directory. Only the WSGI application should serve requests. Keep directory listings and static file serving off for this directory.
2. Create one secret per publisher on the host. This example initializes a new registry with the root publisher and Alice. File creation fails if a registry already exists.

   ```sh
   umask 077
   python3 - <<'PY'
   import json, secrets
   with open("users.json", "x") as f:
       json.dump({slug: secrets.token_urlsafe(32) for slug in ("", "alice")}, f, indent=2)
   PY
   ```

3. Run a WSGI server as an unprivileged user. One example uses Gunicorn in a virtual environment. Have the host's service manager supervise the last command.

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install gunicorn
   .venv/bin/gunicorn --workers 1 --bind 127.0.0.1:8876 sharing:application
   ```

4. Point the DNS record for `quotidian.dreev.es` at the host. Terminate HTTPS there and proxy this hostname to the receiver. A Caddy site block can look like this.

   ```caddyfile
   quotidian.dreev.es {
       reverse_proxy 127.0.0.1:8876
   }
   ```

5. Give each publisher only the key for their path. The empty slug corresponds to `/`. Other slugs start with a lowercase letter and contain up to 48 lowercase letters, digits or hyphens. A registered path returns 404 until its first successful PUT. Removing a key disables reads and writes for that path. Its data under `shared/user-<slug>/` remains on disk. Never reassign a path with an old user's data in place.

## Enable the laptop publisher

Create `publish.json` beside `quotidian.py` with permissions 0600. For the root page, use an empty string as the slug. An example for Alice follows.

```json
{"slug": "alice", "key": "REPLACE_WITH_ALICES_GENERATED_KEY"}
```

Start `python3 quotidian.py`. The first upload uses the startup readings. Subsequent uploads share the local polling and per-login locks even with no browser tab open. Failed uploads print a traceback in the terminal. Remove `publish.json` and restart to stop updates. To take the page offline, also remove the corresponding entry from the server's `users.json`.

For an offline check of both ends, run `python3 -W error -m unittest sharing_quals`. It uses temporary directories, an in-process WSGI receiver and a mocked HTTPS upload.
