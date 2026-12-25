[this is all agent-generated]

# Accounts and optional sharing

## Set up your accounts

Golemetry reads Claude and Codex through logins of its own, one folder per account, so that switching accounts in Claude Code or Codex doesn't change whose numbers a row shows. Only the mark on the accounts in use moves. Make those logins first.

1. For each Claude account, pick a folder name, here `.claude-personal`, and sign in there:

   ```sh
   CLAUDE_CONFIG_DIR=~/.claude-personal claude auth login
   CLAUDE_CONFIG_DIR=~/.claude-personal claude auth status
   ```

   The second command shows the account's `orgId`. Write the folder without a `/` at the end: on a Mac, Claude Code files the login under the folder's exact path, and the dashboard looks for the one without. If Claude Code is installed only as a VS Code extension, the program is `~/.vscode/extensions/anthropic.claude-code-<version>-<platform>/resources/native-binary/claude`, where `<version>-<platform>` is for instance `2.1.355-darwin-arm64`. Take the newest if there are several.

2. For each Codex account, do the same with a folder such as `.codex-work`. Codex wants the folder to exist. The last command shows the account's id.

   ```sh
   mkdir ~/.codex-work
   CODEX_HOME=~/.codex-work codex login
   python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["tokens"]["account_id"])' ~/.codex-work/auth.json
   ```

3. Antigravity and GitHub Copilot need no folder. Sign in with `agy login` and `gh auth login`. Claude Duet has no login that the dashboard could use. Its number is typed in by hand: click the `—` on its row, later the percentage, and enter what Claude's usage page says, as used and limit without dollar signs, such as `56.40/500`.

4. Run `python3 golemetry.py`. It needs Python 3.11 or later, and the `/usr/bin/python3` of macOS is older. It opens the page in the browser and has to keep running. Ctrl-C ends it.

5. Open "Advanced settings" at the end of the page, fill in the form and press the button at its end. Nothing changes before that, and the page shows no new readings in the meantime. To drop a change instead, close the section and reload the page.

   - The first box says whether Fable is the better Claude model. If it is ticked, each Claude account that has a limit for Fable gets one bar for Fable's half of the week and one for the other models, which can use the whole week. If not, one bar for all models.
   - `+` beside Claude or Codex adds an account, and `×` takes one away. An account has three fields: the name of its folder, a name for its rows, and its id from step 1 or 2. The folders have to be directly in the home directory, and their names are written without `~/`.
   - The name is optional. Without it, a Claude row has the organization's name and a Codex row the workspace's name followed by `Codex`. A Codex workspace without a name goes by its folder, and so does any account without a name in the form until its first reading.
   - The last boxes say which of Antigravity, Claude Duet and GitHub Copilot to show.

   Every account needs a folder and an id, and each of them can occur only once. If something is wrong, the reason appears beside "Advanced settings", and the dashboard goes on with the settings it had.

The browser in which you press the button keeps the settings (in its `localStorage`, for the address `http://127.0.0.1:8765`). Nothing else does. The dashboard forgets them when it stops, and the page that it opens at the next start hands them over again, so nothing is read before that. While it runs, every browser shows the same rows, and a change made in any of them counts for all. After a restart, the settings of the browser that opens the page first count. One in which the button was never pressed has none, and to a browser `http://localhost:8765` is another address. Deleting the browser's data for the address deletes the settings, but not the history. That belongs to the account's id, so it outlives another name, another folder, and an account's absence from the form.

A change shows at once. A new account has a row with a `—` at first, and its first reading after about half a minute. So does a row that had an error, for instance because of a typo in the folder. When a login is missing or has run out, which happens to Claude's after about four weeks, its row is gray and shows the command that signs in again. The button on the command's left end runs it, and a click on the command itself copies it. The row looks the same when the login belongs to another account than the id says. The command's tooltip then names both ids. If the one in the form is wrong, correct it there instead of signing in again. Don't use the dashboard's folders for anything else.

## What gets published

Nothing, unless you turn it on as described below.

Anyone who knows or guesses a page's address can read it. Look at the names of your rows first, since an organization's name can identify you or your employer. A name in the form replaces it. Claude names a personal account's organization after your email address, so such an account needs a name in the form. While any row's name has an `@` in it, the laptop uploads nothing at all.

The laptop sends the rows' names and colors, and for each row the time of the reading, the percentage and its number of decimals, the length and the end of the period, the short limit, whether the row is itself a short limit, whether it has the orange bracket, the share of its quota that the account's other models have used, when free resets run out, and whether Codex allows use right now. It sends no HTML, logins, error messages, dollar amounts or token counts. A service that hasn't been read since `golemetry.py` was started isn't sent. So if a login has run out and you restart, its row is missing from the page until it can be read again. One whose last read failed is sent with its last reading, and its age goes on counting.

The receiver makes a read-only page from that, with its own history of each row from the first upload on. The history belongs to the row's name, so a renamed row starts anew. Graphs, sorting and alarms work there. Left out are the pills beside a name (free resets, extra usage and the account switch), the mark on the accounts in use, the weekly split in the tooltip of a name, the token counts, the graph of waste, the settings and the word in the header. An open page reloads every five minutes. While the laptop is off, the last page stays up.

## Deploy the receiver

Uploads go to `https://golemetry.dreev.es`, which is `ORIGIN` at the top of `sharing.py`. To publish there, you need a key from its owner and can skip this section. For a host of your own, first change `ORIGIN` to its address, on the laptop and in the copy on the host, and use its name in step 4. The qual `test_publish` expects the old address and has to change with it.

1. On a host with Python 3.11 or later, put `sharing.py`, `guts.py`, `favicon.svg` and `preview.png` in a private folder. Run the service there with a persistent, writable folder `shared/`. Only the WSGI application should answer requests. Leave directory listings and static files off for this folder.

2. Create one key per publisher, in that folder and as the user that will run the service. Nobody else can read the list, and while the service can't read it, every request gets an error 500. This makes a new list with the owner of `/` and with Alice. It fails if there is a list already. To add somebody later, write another name and key into `users.json` by hand. A key has 32 to 128 letters, digits, `-` and `_`, and no two paths can have the same one. If the list breaks these rules, every request fails. The receiver reads it at every request, so a change needs no restart.

   ```sh
   umask 077
   python3 - <<'PY'
   import json, secrets
   with open("users.json", "x") as f:
       json.dump({slug: secrets.token_urlsafe(32) for slug in ("", "alice")}, f, indent=2)
   PY
   ```

3. Run a WSGI server as an unprivileged user, for example Gunicorn in a virtual environment. Let the host's service manager keep the last command running.

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install gunicorn
   .venv/bin/gunicorn --workers 1 --bind 127.0.0.1:8876 sharing:application
   ```

4. Point the DNS record for `golemetry.dreev.es`, or for the name you put in `ORIGIN`, at the host. Let a web server there handle HTTPS and pass the requests for this name on to the receiver. With Caddy:

   ```caddyfile
   golemetry.dreev.es {
       encode gzip
       reverse_proxy 127.0.0.1:8876
   }
   ```

5. Give each publisher the key for their own path and no other. The empty name in `users.json` is `/`. Other names start with a lowercase letter and have up to 48 lowercase letters, digits and hyphens. A path answers 404 until its first upload. Taking its key out of `users.json` closes it for reading and writing. Its data stays in `shared/user-<name>/`. Remove that before giving the path to someone else.

After an update of `guts.py` or `sharing.py`, copy both to the host and restart the service.

## Turn on uploads

Create `publish.json` beside `golemetry.py`, readable only by you (permissions 0600). For the page at `/`, leave the slug empty. For Alice:

```json
{"slug": "alice", "key": "REPLACE_WITH_ALICES_GENERATED_KEY"}
```

Restart `python3 golemetry.py`. Once its page is open and has handed over the settings, it uploads a first set of readings, and then a fresh one every five minutes, also with no tab open. A change to the settings or to `guts.py` reaches the next upload by itself. A failed upload prints the reason in the terminal, with the name of the row if there is something wrong with one. Two rows can't have the same name.

To stop, delete `publish.json` and restart. To take the page down as well, remove its entry from `users.json` on the host.

`python3 -W error -m unittest sharing_quals` checks both ends on your own machine, without a network.
