[this is all agent-generated]


# Usage dashboard

Shows where you stand on five limits: Claude Duet credit, your Claude plan (non-Fable and Fable), OpenAI Codex, Antigravity (both Gemini models and Claude/GPT models), and GitHub Copilot. Fetches all five, prints a summary in the terminal, writes `dashboard.html` in the project directory, opens `http://127.0.0.1:8765/`, and stays running so the refresh button and inline `Claude Duet` entry work with zero command-line parameters.

Python 3.11+, standard library only. Embeds no secrets. Each CLI's existing login is read on your machine and sent only to that CLI's own server.

    python3 usage_dashboard.py   # fetch all five, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # no network, no real accounts

`dashboard.html` and `duet.json` are gitignored so personal usage data stays local.

Human-specified copy in the HTML dashboard (model names, `"Resets in ..."`, `"Fetched ... ago"`) is preserved verbatim per `AGENTS.md` rule 9. All other user-facing words (CLI text, error messages, button `aria-label`s) are Latin per `AGENTS.md` rule 10 and live in the dict `L` at the top of `usage_dashboard.py`, each with a TODO comment giving the intended English. Field names from the services' APIs (`five_hour`, `planType`, `premium_interactions`...) are shown raw in CLI output.

## One source per service, no fallbacks

| Service | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `duet.json` in this directory (click the `Claude Duet` `%` / `—` in the browser and type `USED/LIMIT`, e.g. `56.40/500`) | manual | Only the number you typed, dated when you typed it. No OAuth API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with Claude Code's login (macOS Keychain item `Claude Code-credentials`; elsewhere `~/.claude/.credentials.json`) | unofficial | HTML ranks non-Fable and Fable against half of the shared week each. The CLI keeps the raw `seven_day` total, `Fable weekly`, `five_hour`, `seven_day_breakdown`, `weekly_scoped_shares`, and `extra_usage`. This endpoint is undocumented and can change without notice. |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read` | official | `168h` (`Codex`) in HTML; CLI also shows `5h`, plan, and credit balance. Codex refreshes its own login. |
| Antigravity | `agy usage --json` (`PATH` or `~/.gemini/bin`) | official | Weekly `Gemini Models` (`Gemini`) and `Claude and GPT models` (`Antigravity Opus/GPT`) in HTML; CLI also shows `5h` caps and model group descriptions. |
| GitHub Copilot | `gh api copilot_internal/user` | unofficial | Monthly `premium_interactions` (`Copilot`) in HTML; CLI also shows remaining / entitlement and unlimited tiers. Undocumented; can change without notice. |

Any failure (missing login, expired token, HTTP error, unexpected response shape) renders that model as a hatched dashed error row with `—` in HTML (raw error stored in `data-error`) and prints the full error in the terminal. Nothing is guessed or patched up.

Things the services don't expose: dollar/token weights across services (all report percent of their own limit), and Duet's reset time over OAuth.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), Codex's session logs in `~/.codex/sessions` (stale by design), and deprecated `gemini-cli`. None is used as a fallback.

## Reading the bars

The dashboard shows usage. Antigravity reports the fraction remaining. For instance, 63.8% left rounds to 64% in the extension and corresponds to 36.2% used on the dashboard.

Hover over either Claude label to see the weekly total and the two budgets. With 10% used overall and 16% of the Fable limit used, Fable accounts for 8 points of the week. The other 2 points use 4% of the non-Fable budget. At 120% on Claude non-Fable, pink stripes cover the last 20% of the Fable bar. Solid orange still measures actual Fable use. The space between the two is available for Fable.

Hover over a countdown for its reset day, date and Pacific time. The small age beside each refresh button measures time since that reading. Hover over the age for the timestamp. For Copilot this is the provider's snapshot time when available. For Duet it is the saved entry time.

The solid tick stays at the time of that reading. The taller, translucent tick advances once per second. On a weekly bar 540 pixels wide, five minutes moves it about a quarter of a pixel. The extended tips let you see it even when the two positions overlap.

Priority is the fraction of spendable quota left divided by the fraction of the window left. Hover over the percentage to see that multiple and the required daily rate. For example, with 60% left halfway through a week, you need to use 1.2× the normal pace, or about 17.1% per day. The order updates on fetch. The services do not report comparable token allotments.

Each row refreshes its own source. Claude non-Fable and Claude Fable update together, as do Gemini and Antigravity Opus/GPT. Duet rereads the local file. The footer refreshes everything and shows the age of the last full fetch.

Visible tabs poll every five minutes. A tab that was hidden checks for overdue data on return. Concurrent polls share a fetch. Refreshing one source leaves the next full poll on schedule.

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
8. `priority_rows` / `window_start` / `ideal_pct` / `required_pace`: `burst` windows are excluded from waste ranking; exhausted or elapsed windows sort below usable windows. Higher required multiples come first, and earlier UTC resets break ties. Windows lacking `used_pct` or `ideal_pct` go to `unranked`; daily burn rate returns `None` when exhausted or past reset.
9. Formatting & CLI (`countdown`, `format_age`, `format_hms`, `used_1dp`, `worst`, `reset_text`, `pace_status`, `text_report`): unit buckets for CLI relative age and leading-unit truncation for thin-space HMS strings; `used_1dp` and `worst` cap non-exhausted `<100%` values at `99.9` / `99%` and normalize `-0` to `0` so `<100%` never displays as `100%` / `0.0%` left; null reset shows unknown, past shows passed; `>= 100%` shows exhausted while `gap <= 0` shows ahead/safe; CLI prints optional `pace_rate`, `detail`, `notes`, and error lines only when present.
10. HTML & client JS (`bar_meta`, `error_bars`, `render_row`, `html_page`): unified two-tier row template with three visual states (active, `.is-exhausted` when `used_pct + lost_pct >= 100`, `.is-error` when `used_pct is None`); `.reset` renders for known resets and both ticks require a duration; `Claude Duet` renders `.pct` as `.duet-btn` for inline editing; errored services emit their mapped model rows from `BAR_META`; inline JS ticks every second (plus on `visibilitychange`), toggles `.is-stale` at `STALE_S`, disables interactive buttons under `file://`, handles `POST /refresh` and `POST /poll` loading/error states, and opens/submits the inline `.duet-input` (`Enter` → `POST /duet`, `Escape`/blur → cancel).
11. Local server & `main` (`make_handler`, `main`): rejects non-loopback or duplicate `Host` headers (`403`, DNS-rebinding guard); `GET /` serves `dashboard.html` with `Cache-Control: no-store` (`404`/`500` on missing/unreadable file); `POST /refresh`, `POST /poll` and `POST /duet` require `X-Refresh: 1` (`403` otherwise), `POST /duet` enforces a single ASCII-digit `Content-Length` `<= 64`, exact byte count, and strict ASCII `USED/LIMIT` payload (`400` on invalid/truncated input) before atomically writing `duet.json`, all writes atomically replace `dashboard.html` under a lock (`204` on success, `500` on write failure); unknown paths return `404`; `main` asserts no CLI arguments, writes `dashboard.html`, binds `127.0.0.1:8765` (always closing the socket in `finally`), opens the URL, and serves until `KeyboardInterrupt`.
12. `parse_claude` checks a Fable weekly limit has a shared week and any reported allowance is 50%. `dashboard_card` passes other services through and splits Claude only when Fable is present. The existing exhaustion checks in ranking and HTML count usage plus lost quota. The hatch tooltip appears only for a positive loss. When the weekly total has no corresponding Fable reading, `bar_meta` labels the unsplit pool Claude.
13. `tick` calls `refresh` when a poll is due in a visible tab. Both automatic and manual fetches wait for Duet edits to finish and ignore duplicate clicks while busy. If a full fetch fails at the HTTP level the next poll waits a full interval. Inside the server lock, only an automatic poll can reuse a fresh snapshot. `render_row` supplies a pace hint only when there is a positive rate before reset.
14. `make_handler` accepts `POST /refresh/<service>` only for registered readers with the same Host and `X-Refresh` checks as full refresh. Under the existing lock it replaces that raw card and renders the new order. A failed write leaves the previous cards in memory. A failed row request marks its own button and leaves the polling deadline alone.

## Sources

- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Antigravity quota: `agy usage --json`
- GitHub Copilot quota: `gh api copilot_internal/user`
- Rules followed: https://raw.githubusercontent.com/beeminder/road/master/AGENTS.md
