[this is all agent-generated]


# Usage dashboard

Shows where you stand on five limits: Claude Duet credit, your Claude plan (overall weekly + Fable separately), OpenAI Codex, Antigravity (both Gemini models and Claude/GPT models), and GitHub Copilot. Fetches all five, prints a summary in the terminal, writes `dashboard.html` in the project directory, opens `http://127.0.0.1:8765/`, and stays running so the refresh button and inline `Claude Duet` entry work with zero command-line parameters.

Python 3.11+, standard library only. Embeds no secrets. Each CLI's existing login is read on your machine and sent only to that CLI's own server.

    python3 usage_dashboard.py   # fetch all five, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # 55 quals, no network, no real accounts

`dashboard.html` and `duet.json` are gitignored so personal usage data stays local.

Human-specified copy in the HTML dashboard (model names, `"Resets in ..."`, `"Fetched ... ago"`) is preserved verbatim per `AGENTS.md` rule 9. All other user-facing words (CLI text, error messages, button `aria-label`s) are Latin per `AGENTS.md` rule 10 and live in the dict `L` at the top of `usage_dashboard.py`, each with a TODO comment giving the intended English. Field names from the services' APIs (`five_hour`, `planType`, `premium_interactions`...) are shown raw in CLI output.

## One source per service, no fallbacks

| Service | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `duet.json` in this directory (click the `Claude Duet` `%` / `—` in the browser and type `USED/LIMIT`, e.g. `56.40/500`) | manual | Only the number you typed, dated when you typed it. No OAuth API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with Claude Code's login (macOS Keychain item `Claude Code-credentials`; elsewhere `~/.claude/.credentials.json`) | unofficial | `seven_day` (`Claude Opus`) and `Fable weekly` (`Claude Fable`) in HTML; CLI also shows `five_hour`, `seven_day_breakdown`, `weekly_scoped_shares`, and `extra_usage`. Undocumented; can change without notice. |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read` | official | `168h` (`Codex`) in HTML; CLI also shows `5h`, plan, and credit balance. Codex refreshes its own login. |
| Antigravity | `agy usage --json` (`PATH` or `~/.gemini/bin`) | official | Weekly `Gemini Models` (`Gemini`) and `Claude and GPT models` (`Antigravity Opus/GPT`) in HTML; CLI also shows `5h` caps and model group descriptions. |
| GitHub Copilot | `gh api copilot_internal/user` | unofficial | Monthly `premium_interactions` (`Copilot`) in HTML; CLI also shows remaining / entitlement and unlimited tiers. Undocumented; can change without notice. |

Any failure (missing login, expired token, HTTP error, unexpected response shape) renders that model as a hatched dashed error row with `—` in HTML (raw error stored in `data-error`) and prints the full error in the terminal. Nothing is guessed or patched up.

Things the services don't expose: dollar/token weights across services (all report percent of their own limit), and Duet's reset time over OAuth.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), Codex's session logs in `~/.codex/sessions` (stale by design), and deprecated `gemini-cli`. None is used as a fallback.

## Known failure modes

- Claude: HTTP 401 means Claude Code's token expired. Run any Claude Code command, then click `↻` to refresh. macOS may ask once for permission to read the Keychain item.
- Codex: an API-key login has no plan windows, so none will appear.
- Antigravity: if `agy` is not signed in, run `agy login` and refresh.
- GitHub Copilot: if `gh` is not signed in, run `gh auth login` and refresh.

## Every branch in the code

Listed per `AGENTS.md` rule 12, so each can be questioned:

1. `make_card` / `fetch_json` / `opt_iso` / `atomic_write`: HTTP errors and any service-reader exception become that service's error card; null timestamps pass through as `None`; `atomic_write` removes temp files on any failure before re-raising.
2. `claude_token`: macOS reads the Keychain, other systems read the file.
3. `parse_claude` / `format_extra_usage`: top-level objects with `utilization` and `resets_at` become windows (`five_hour` marked `burst`, `seven_day_*` gets 7d duration); `seven_day_breakdown` attaches sub-bars and exact start when present; `limits` entries with non-null `scope` become windows (`weekly` gets 7d duration, attaching `weekly_scoped_shares` when present); `extra_usage` formats cleanly when enabled with non-null spend/limit/utilization (scaled by integer `decimal_places` with optional `currency`), `L["off"]` when disabled, or raw JSON otherwise.
4. `parse_codex` / `opt_dict`: null primary/secondary windows are skipped; windows `<= 360` minutes are marked `burst`; null `credits`/`rateLimitResetCredits` map to `{}`.
5. `codex_rate_limits`: skips notifications/server requests until integer reply id arrives, EOF raises `codex_eof`, deadline raises `TimeoutError`.
6. `parse_antigravity`: missing `remaining_fraction` stays `None` (rendered as an error row, not hidden); `5h` buckets are marked `burst`.
7. `parse_copilot` / `month_duration_s`: unlimited snapshots go to `notes`; limited snapshots become windows; monthly duration computes in UTC only when reset falls on day 1; latest snapshot `timestamp_utc` becomes `as_of` when present.
8. `priority_rows` / `window_start` / `ideal_pct` / `required_pace`: `burst` windows are excluded from waste ranking; exhausted (`>= 100%`) windows always sort below usable windows (ordered by soonest UTC reset); windows lacking `used_pct` or `ideal_pct` go to `unranked`; daily burn rate returns `None` when exhausted or past reset.
9. Formatting & CLI (`countdown`, `format_age`, `format_hms`, `used_1dp`, `worst`, `reset_text`, `pace_status`, `text_report`): unit buckets for CLI relative age and leading-unit truncation for thin-space HMS strings; `used_1dp` and `worst` cap non-exhausted `<100%` values at `99.9` / `99%` and normalize `-0` to `0` so `<100%` never displays as `100%` / `0.0%` left; null reset shows unknown, past shows passed; `>= 100%` shows exhausted while `gap <= 0` shows ahead/safe; CLI prints optional `pace_rate`, `detail`, `notes`, and error lines only when present.
10. HTML & client JS (`bar_meta`, `error_bars`, `render_row`, `html_page`): unified two-tier row template with three visual states (active, `.is-exhausted` when `used_pct >= 100`, `.is-error` when `used_pct is None`); `.reset` and `.now` render only when timed; `Claude Duet` renders `.pct` as `.duet-btn` for inline editing; errored services emit their mapped model rows from `BAR_META`; inline JS ticks every second (plus on `visibilitychange`), toggles `.is-stale` at `STALE_S`, disables interactive buttons under `file://`, handles `POST /refresh` loading/error states, and opens/submits the inline `.duet-input` (`Enter` → `POST /duet`, `Escape`/blur → cancel).
11. Local server & `main` (`make_handler`, `main`): rejects non-loopback or duplicate `Host` headers (`403`, DNS-rebinding guard); `GET /` serves `dashboard.html` with `Cache-Control: no-store` (`404`/`500` on missing/unreadable file); `POST /refresh` and `POST /duet` require `X-Refresh: 1` (`403` otherwise), `POST /duet` enforces a single ASCII-digit `Content-Length` `<= 64`, exact byte count, and strict ASCII `USED/LIMIT` payload (`400` on invalid/truncated input) before atomically writing `duet.json`, both atomically rewrite `dashboard.html` under a lock (`204` on success, `500` on write failure); all other paths return `404`; `main` asserts no CLI arguments, writes `dashboard.html`, binds `127.0.0.1:8765` (always closing the socket in `finally`), opens the URL, and serves until `KeyboardInterrupt`.

## Sources

- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Antigravity quota: `agy usage --json`
- GitHub Copilot quota: `gh api copilot_internal/user`
- Rules followed: https://raw.githubusercontent.com/beeminder/road/master/AGENTS.md
