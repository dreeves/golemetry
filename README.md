Claude: "

# Usage dashboard

Shows where you stand on four limits: Claude Duet credit, your Claude plan, OpenAI Codex and Gemini CLI. Prints a one-line summary plus details, and writes `~/.config/usage-dashboard/dashboard.html` with one card per service: percent used per limit window, reset time in America/Los_Angeles, and when the numbers were read.

Python 3.11+, standard library only. Embeds no secrets. Each CLI's existing login is read on your machine and sent only to that CLI's own server.

    python3 usage_dashboard.py                     # fetch, print, write the page
    python3 usage_dashboard.py --set-duet 219 500  # Duet dollars used this week, weekly limit
    python3 quals.py                               # 17 quals, no network, no real accounts

Exit code is 1 if any card has an error, so cron or a wrapper can notice.

User-facing words in the script are Latin per beeminder/road AGENTS.md rule 9. They all live in the dict `L` at the top of `usage_dashboard.py`, each with a TODO comment giving the intended English. Field names from the services' APIs (five_hour, planType...) are shown raw.

## One source per service, no fallbacks

| Card | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `~/.config/usage-dashboard/duet.json`, set with `--set-duet` | manual | Only the number you typed, dated when you typed it. No API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with Claude Code's login (macOS Keychain item `Claude Code-credentials`; elsewhere `~/.claude/.credentials.json`) | unofficial | five_hour, seven_day and model-scoped weekly limits such as Fable, with reset times. Undocumented; can change without notice. |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read` | official | 5h and 168h windows, plan, credit balance. Codex refreshes its own login. |
| Gemini CLI | `POST https://cloudcode-pa.googleapis.com/v1internal:loadCodeAssist`, then `:retrieveUserQuota`, with `~/.gemini/oauth_creds.json` | unofficial | Percent used per model and reset time, plus tier names. The official view is `/stats model` in Gemini CLI. |

Any failure (missing login, expired token, HTTP error, unexpected response shape) becomes a red banner on that card with the raw error. Nothing is guessed or patched up.

Things the services don't expose: tokens remaining against a fixed cap (all four report percent of their own limit), and Duet's reset time.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), and Codex's session logs in `~/.codex/sessions` (stale by design). Either could replace a live source; neither is used as a fallback.

## Known failure modes

- Claude: HTTP 401 means Claude Code's token expired. Run any Claude Code command, then rerun. macOS may ask once for permission to read the Keychain item.
- Gemini: an expired token is reported, not refreshed. Run `gemini` once, then rerun. If Gemini CLI's encrypted keychain storage is on, the creds file doesn't exist and the card says so.
- Codex: an API-key login has no plan windows, so the card will show none.

## Every branch in the code

Listed per AGENTS.md rule 11, so each can be questioned:

1. `claude_token`: macOS reads the Keychain, other systems read the file.
2. `parse_claude`: a top-level field is a window only if it's an object with `utilization`; a `limits` entry is added only if it has a `scope` (unscoped ones repeat the top-level windows).
3. `parse_codex`: a null primary or secondary window is skipped.
4. `codex_rate_limits`: notifications are skipped while waiting for the reply with the request's id.
5. Gemini: a bucket without `remainingFraction` is shown grayed out with "?", not hidden.
6. Any `resets_at` that's null shows "reset unknown"; a reset already past shows "already passed".
7. Duet: no file means an error card.
8. Rendering: the error banner appears only when there's an error; a "?" bar is gray.
9. `main`: `--set-duet` writes the file and exits; otherwise it builds the dashboard.

## Run it on a schedule (untested)

cron, every 15 minutes (cron's PATH is minimal, so give it the one `codex` is on):

    */15 * * * * PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin python3 /path/to/usage_dashboard.py >/dev/null 2>&1

macOS launchd: save as `~/Library/LaunchAgents/local.usage-dashboard.plist`, then `launchctl load ~/Library/LaunchAgents/local.usage-dashboard.plist`.

    <?xml version="1.0" encoding="UTF-8"?>
    <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
    <plist version="1.0"><dict>
      <key>Label</key><string>local.usage-dashboard</string>
      <key>ProgramArguments</key><array>
        <string>/usr/bin/env</string><string>python3</string><string>/path/to/usage_dashboard.py</string>
      </array>
      <key>EnvironmentVariables</key><dict>
        <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
      </dict>
      <key>StartInterval</key><integer>900</integer>
    </dict></plist>

The page doesn't reload itself; refresh the browser tab after a run.

## Sources

- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Gemini quota calls: google-gemini/gemini-cli `packages/core/src/code_assist/server.ts`, `types.ts`, `packages/core/src/config/config.ts`, `config/storage.ts`
- Gemini daily request caps (Pro 1,500, Ultra 2,000) and `/stats model`: https://geminicli.com/docs/resources/quota-and-pricing
- Rules followed: https://raw.githubusercontent.com/beeminder/road/master/AGENTS.md

"
