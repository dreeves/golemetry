[this is all agent-generated]


# Usage dashboard

Shows where you stand on seven limits: Claude Duet credit, your Claude plan and your METU Atlas Group seat (each non-Fable and Fable), Codex on your own ChatGPT plan and on your METU ATLAS Workspace seat, Antigravity (both Gemini models and Claude/GPT models), and GitHub Copilot. Fetches all seven, writes `dashboard.html` in the project directory, opens `http://127.0.0.1:8765/`, and stays running so the refresh button and inline `Claude Duet` entry work with zero command-line parameters.

Python 3.11+, standard library only. Embeds no secrets. Each CLI's login is read on your machine and sent only to that CLI's own server. The two Claude logins are the dashboard's own, made and refreshed by Claude Code. The two Codex logins are the dashboard's own too, made and refreshed by Codex.

    python3 quotidian.py   # fetch all seven, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # no network, no real accounts; needs Google Chrome in /Applications

The browser quals in `quals.py` run the page's own script in headless Chrome with sample readings, a frozen clock and a temporary profile. They check the live durations, the stale color, the five-minute poll, and percentage placement at two bar widths, including collisions with the ticks.

`dashboard.html`, `duet.json`, and `assumptions.json` are gitignored so personal usage data and estimates stay local.

Human-specified copy in the HTML dashboard (model names and the words around the reset countdowns, all in `html_page`) is preserved verbatim per `AGENTS.md` rule 9. All other user-facing words (CLI text, error messages, hover text) are Latin per `AGENTS.md` rule 10 and live in the dict `L` at the top of `quotidiguts.py`, each with a TO-DO [without hyphen] comment giving the intended English.

## One source per service, no fallbacks

| Service | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `duet.json` in this directory (click the `Claude Duet` `%` / `—` in the browser and type `USED/LIMIT`, e.g. `56.40/500`) | manual | Only the number you typed, dated when you typed it. No OAuth API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with the dashboard's own Claude Code login for the personal organization, made with `CLAUDE_CONFIG_DIR=/Users/dreeves/.claude-personal` (macOS Keychain item `Claude Code-credentials-b3dbe950`: the suffix is the first 8 hex digits of the SHA-256 of that exact path, so a trailing slash names a different, empty login; elsewhere `~/.claude-personal/.credentials.json`) | unofficial | HTML ranks non-Fable and Fable against half of the shared week each. This endpoint is undocumented and can change without notice. |
| Claude METU | The same endpoint with the dashboard's own login for the METU Atlas Group, made with `CLAUDE_CONFIG_DIR=/Users/dreeves/.claude-metu` (Keychain item `Claude Code-credentials-00d451fd`; elsewhere `~/.claude-metu/.credentials.json`) | unofficial | The same two halves as Claude plan, for the METU Atlas Group's Team plan. |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read`, started with `CODEX_HOME=~/.codex-personal`: the dashboard's own Codex login for the personal ChatGPT account | official | `168h` (`Codex`). Codex refreshes its own login. |
| Codex METU | The same, started with `CODEX_HOME=~/.codex-metu`: the dashboard's own Codex login for the METU ATLAS Workspace | official | `168h` (`METU Codex`). |
| Antigravity | `agy usage --json` (`PATH` or `~/.gemini/bin`) | official | Weekly `Gemini Models` (`Gemini`) and `Claude and GPT models` (`Antigravity Opus/GPT`). |
| GitHub Copilot | `gh api copilot_internal/user` | unofficial | Monthly `premium_interactions` (`Copilot`). Undocumented; can change without notice. |

Neither Claude row reads the login in Claude Code's default folder, `~/.claude`, which `/` → Switch account replaces, so the account VS Code is on never changes a row. Run no Claude Code sessions in the dashboard's two folders. An access token lasts 8 hours. When a stored one has expired, the reader runs `claude -p /usage` with that folder as `CLAUDE_CONFIG_DIR`, which makes Claude Code refresh its own login without a model call (0 turns and 0 tokens on Dec 16), and then reads the new token. `claude` is taken from `PATH`, else from the newest `~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary`. A refresh does not extend the login itself: each needs a new browser sign-in about every four weeks.

Neither Codex row reads the login in Codex's default folder, `~/.codex`, which the Codex CLI, its VS Code extension and the ChatGPT app share, and which signing in from any of them replaces. Each row starts `codex app-server` with its own folder as `CODEX_HOME`. The rate-limits reply names the account it describes (`accountId`, which the protocol marks optional but codex 0.177.3 sent in every reply on Dec 16), and the reader checks it against `CODEX_LOGINS`, so a bar can't show another account's numbers. Run no Codex sessions in the dashboard's two folders.

Codex refreshes each of those logins itself. The rate-limits read goes through Codex's `AuthManager::auth()`, which refreshes a ChatGPT login whose access token has expired or will within 5 minutes, before the read is answered (codex 0.177.3 source). An access token lasts 10 days. On Dec 16 the METU login's token was marked expired: the next dashboard read took 2.3 seconds and left a new token pair in the folder. A refresh replaces the refresh token too, which is why each folder has its own browser sign-in rather than a copy of another folder's login. How long a Codex login lasts before it needs a new sign-in is unknown.

Each of the two folders has a `config.toml`, which is machine setup and not in the repo. It sets `forced_chatgpt_workspace_id`, so `codex login` asks the sign-in page for that account alone (`allowed_workspace_id` in the sign-in URL). It also turns off Codex's `plugins` and `remote_plugin` features. With them on, Codex downloaded plugin bundles into the folders it was started in: 34 MB in the personal folder within minutes of its first reads. Codex ignores settings it doesn't recognize, with a warning. To remake a folder, write its `config.toml` before signing in, with that row's account id from `CODEX_LOGINS`:

    forced_chatgpt_workspace_id = "<account id>"
    [features]
    plugins = false
    remote_plugin = false

At startup, the terminal prints the local URL on stdout and each failed service with its error on stderr. A failed fetch also marks the affected bars with `—` and stores the error in `data-error`. When the server stops, the exit code is 1 if any service failed at startup and 0 otherwise.

Things the services don't expose: dollar/token weights across services (all report percent of their own limit), and Duet's reset time over OAuth.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), Codex's session logs in `~/.codex/sessions` (stale by design), and deprecated `gemini-cli`. None is used as a fallback.

## Reading the bars

The dashboard shows usage. Antigravity reports the fraction remaining. For instance, 63.8% left rounds to 64% in the extension and corresponds to 36.20% used on the dashboard.

The same usage can appear as 49% for Claude or Codex, 49.0% for Copilot, and 49.00% for Antigravity or Duet. These reflect the observed reporting increments and the ratios available for Antigravity and Duet. Finer readings retain up to two decimal places. Ranking uses the unrounded values.

Hover over either Claude label to see the weekly total and the two budgets. With 10% used overall and 16% of the Fable limit used, Fable accounts for 8 points of the week. The other 2 points use 4% of the non-Fable budget. At 120% on Claude non-Fable, pink stripes cover the last 20% of the Fable bar. Solid orange still measures actual Fable use. The space between the two is available for Fable.

The orange bracket marks 100% on Claude non-Fable. Spending beyond it takes quota from Fable. Orange stripes show how far non-Fable usage leads the solid tick. You can still reach 100% Fable until pink stripes appear on the Fable bar. While non-Fable is ahead of pace and below 100%, hover over the bracket for when it is projected to reach 100%, based on average non-Fable usage since the week began.

The percentage sits just inside the right edge of the colored fill. If it won't fit between the ticks and the edges, it sits just beyond the fill. Hover over the bar for stronger contrast. Hover over a countdown for its reset day, date and Pacific time. The age beneath each refresh icon is part of the same button. For Copilot it counts from the provider's snapshot time when available. For Duet it counts from the saved entry time.

The solid tick stays at the time of that reading. The taller, translucent tick advances once per second. On a weekly bar 540 pixels wide, five minutes moves it about a quarter of a pixel. The extended tips let you see it even when the two positions overlap.

The default order uses the fraction of spendable quota left divided by the fraction of the window left. For example, with 60% left halfway through a week, you need to use 1.2× the normal pace.

Open **Assumptiones** below the bars to estimate how much work each full allowance buys. One unit is a full week of Codex on your own plan. The METU Codex week gets an estimate of its own. Each Claude estimate covers its own half of the shared week. The dashboard ranks estimates by work left divided by days left. For example, if a full Copilot month is worth 0.1 Codex weeks and half remains with ten days left, the target is 0.5% of a Codex week per day.

The gray placeholder is the default size in weeks, about 4.43 for a 31-day month. Clear an estimate and press **Serva** to restore that default. A dot beside **Assumptiones** indicates unsaved changes. Refreshes wait while edits are pending. Saving reorders the cached bars without fetching usage or moving the polling deadline.

Each row refreshes its own source. Claude non-Fable and Claude Fable update together, as do Gemini and Antigravity Opus/GPT. Duet rereads the local file. The footer button refreshes everything, the same as clicking every row. A row's age turns the stale color once its source's last fetch is `STALE_S` (15 minutes) old.

Visible tabs poll every five minutes, counted from the oldest fetch. A tab that was hidden checks for overdue data on return. Concurrent polls share a fetch. Refreshing one source leaves the next full poll on schedule until every source has been refreshed.

## Editing the dashboard

Save `quotidiguts.py` while the dashboard is running. A visible, idle tab checks the local server every two seconds and reloads when the new page is ready. A manual page reload also checks the source. An open Duet editor or unsaved assumption delays automatic reloads.

The server redraws the cached readings and keeps the original polling deadline. To exercise a changed provider reader immediately, click its refresh button. If loading the code or rendering the page fails, the terminal shows the traceback once for that save. Correct the file and save again. Changes to the launcher, `quotidian.py`, still require a restart.

## Known failure modes

- Claude plan or Claude METU: an error saying the login expired and Claude Code did not refresh it means the login itself ran out, about four weeks after its browser sign-in, or Claude Code could not reach the sign-in server. Run the command the error gives (`CLAUDE_CONFIG_DIR=<that folder> <claude> auth login`), pick that row's organization in the browser, then click `↻`. macOS may ask once for permission to read the Keychain item.
- `claude auth status` does not refresh an expired token in a folder it has already cached a profile for: given a made-up expired login, Claude Code 2.1.348 made no network connection (Dec 16). `claude -p /usage` does: on Dec 16 it replaced a real login marked expired with a token good for 8 more hours.
- Claude plan or Claude METU: an error naming two organization UUIDs means that folder's login belongs to another organization than its bars are labeled for: the browser sign-in picked the wrong one. Sign that folder in again, then click `↻`.
- Codex or METU Codex: an error giving a `CODEX_HOME` folder and the app-server's own words, such as `codex account authentication required to read rate limits`, means that folder's login is missing or has lapsed. Run the command the error ends with (`CODEX_HOME=<that folder> codex login`), then click `↻`. The folder's `config.toml` limits the sign-in to that row's account.
- Codex or METU Codex: an error naming two account ids means that folder's login belongs to another account than its bar is labeled for. Sign that folder in again, then click `↻`.
- Codex or METU Codex: an error saying a login folder is missing ends with the commands that make it. Write the folder's `config.toml` (above) before the sign-in.
- Codex or METU Codex: an error naming `None` as the account means the rate-limits reply stopped naming its account, after a Codex update. Both Codex rows then fail until the reader is changed.
- Codex: an API-key login has no plan windows, so none will appear.
- Antigravity: if `agy` is not signed in, run `agy login` and refresh.
- GitHub Copilot: if `gh` is not signed in, run `gh auth login` and refresh.

## Every branch in the code

Listed per `AGENTS.md` rule 12, so each can be questioned:

1. `make_card` / `fetch_json` / `opt_iso` / `atomic_write`: HTTP errors and any service-reader exception become that service's error card; null timestamps pass through as `None`; `atomic_write` removes temp files on any failure before re-raising.
2. `read_claude_login`: macOS reads the Keychain item named for the login's folder, other systems read `.credentials.json` in it. `claude_token` has one branch: for a login whose stored `expiresAt` has passed it runs `claude -p /usage` and rereads the login. Then, refreshed or not, it asserts the login is unexpired and that its `organizationUuid` is the one `CLAUDE_LOGINS` expects. `claude_exe` searches `PATH`, then the VS Code extension's version folders, newest first.
3. `parse_claude` reads windows with `utilization` and `resets_at`. Each bar uses the tenths in `utilization_precise`, or `percent_precise` for a scoped limit, because the whole-number fields round up (38 for 37.4). A missing precise field, or one more than a point from its whole number, fails loudly. It marks `five_hour` as a burst and uses seven days for `seven_day_*`. A reported start in `seven_day_breakdown` supplies the exact weekly duration. Scoped limits get their own windows. Matching weekly shares must be numeric. For enabled `extra_usage` with spend, limit and utilization, `check_extra_usage` checks those numbers and any currency precision.
4. `parse_codex` skips null windows and marks windows of up to 360 minutes as bursts. `check_optional_dict` accepts objects or null for `credits` and `rateLimitResetCredits`.
5. `codex_rate_limits` has no branch per login. It asserts the login's folder exists and starts the app-server with that folder as `CODEX_HOME`. It skips notifications/server requests until integer reply id arrives, EOF raises `codex_eof`, deadline raises `TimeoutError`. An error reply is quoted beside the folder, and the reply's `accountId` must be the one `CODEX_LOGINS` expects.
6. `parse_antigravity`: missing `remaining_fraction` stays `None` (rendered as an error row, not hidden); `5h` buckets are marked `burst`.
7. `parse_copilot` skips unlimited snapshots and uses the latest timestamp among the limited snapshots, or fetch time when none is dated. `month_duration_s` calculates a UTC calendar month only for resets on day 1.
8. `priority_rows` excludes burst windows and sorts exhausted or elapsed windows below usable ones. `PriorityRow.priority` scales the pace multiple by estimated size divided by window length in weeks. Earlier UTC resets break ties. Windows missing usage, reset time or duration go to `unranked`. `required_pace` returns `None` when exhausted or past reset.
9. The page script's `fmtHms`, the only duration formatter (the server leaves every live duration empty), clamps past countdowns to zero, omits leading zero units and keeps inner zeros. `used_2dp` normalizes negative zero and caps rounded percentages below exhaustion at 99.99%. `format_pct` starts at the source's usual precision and keeps additional decimal places up to hundredths if rounding to fewer places would change the displayed value.
10. HTML & client JS (`bar_meta`, `error_bars`, `render_row`, `html_page`): unified two-tier row template with three visual states (active, `.is-exhausted` when `used_pct + lost_pct >= 100`, `.is-error` when `used_pct is None`); `.reset` renders for known resets and both ticks require a duration; `Claude Duet` renders `.pct` as `.duet-btn` for inline editing; errored services emit their mapped model rows from `BAR_META`; inline JS ticks every second (plus on `visibilitychange`), toggles `.is-stale` on each reading age once its service's last fetch is `STALE_S` old, disables interactive buttons under `file://`, handles `POST /refresh` and `POST /poll` loading/error states, and opens/submits the inline `.duet-input` (`Enter` → `POST /duet`, `Escape`/blur → cancel).
11. Local server & `main` (`make_handler`, `main`): rejects non-loopback or duplicate `Host` headers (`403`, DNS-rebinding guard); `GET /` serves `dashboard.html` with `Cache-Control: no-store` (`404`/`500` on missing/unreadable file); `POST /refresh`, `POST /poll` and `POST /duet` require `X-Refresh: 1` (`403` otherwise), `POST /duet` enforces a single ASCII-digit `Content-Length` `<= 64`, exact byte count, and strict ASCII `USED/LIMIT` payload (`400` on invalid/truncated input) before atomically writing `duet.json`, all writes atomically replace `dashboard.html` under a lock (`204` on success, `500` on write failure); unknown paths return `404`; `main` asserts no CLI arguments, writes `dashboard.html`, binds `127.0.0.1:8765` (always closing the socket in `finally`), opens the URL, and serves until `KeyboardInterrupt`.
12. `parse_claude` checks a Fable weekly limit has a shared week and any reported allowance is 50%. `dashboard_card` passes non-Claude services through and splits each Claude login only when Fable is present. The existing exhaustion checks in ranking and HTML count usage plus lost quota. Only a positive loss adds the `lost` class, which outlines a percentage beyond the fill so it stays legible over the hatching. When the weekly total has no corresponding Fable reading, `bar_meta` labels the unsplit pool with its login's label in `CLAUDE_LOGINS`.
13. `tick` calls `refresh` when a poll is due in an idle, visible tab, and schedules the next poll a full interval later, so a poll that fails at the HTTP level waits a full interval. Both automatic and manual fetches wait for Duet edits to finish and ignore duplicate clicks while busy. Inside the server lock, each POST looks up the services it rereads and a max age; it rereads them unless the oldest of their readings is younger than that. Only `/poll` has a finite max age (`POLL_S`), so only an automatic poll can reuse a fresh snapshot.
14. `make_handler` accepts `POST /refresh/<service>` only for registered readers with the same Host and `X-Refresh` checks as full refresh. Under the existing lock it replaces that raw card, records that service's fetch time and renders the new order, dated by the oldest fetch. A failed write leaves the previous cards and fetch times in memory. A failed row request marks its own button and leaves the polling deadline alone.
15. `render_row` adds the bracket only to a non-Fable reading with a matching Fable window. `fable_marks` checks for a reading inside a current window with Fable still available. Ahead of pace the stripes run from the solid tick to the displayed fill. The bracket always has the same hover text: non-Fable use beyond 100% reduces what Fable can use.

16. `POST /assumptions` uses the same Host and `X-Refresh` checks as refresh. It accepts a JSON object up to 2048 bytes containing only known adjustable bars and finite nonnegative estimates. A null value clears an estimate. The server merges the changed fields under the dashboard lock so a missing service retains its saved estimate.
17. `tick` measures each percentage with its padding. A tick crossing the outside position pushes that position right. A tick crossing the inside position pushes it left. The inside position wins when the whole number fits. The Duet editor follows the number and stops at the left edge of the bar.
18. `dispatch` checks the source modification time. When it changes, `reload_source` checks again under the write lock to avoid duplicate work across tabs. Only a successful redraw replaces the handler. Pending writes use the current handler. `GET /revision` returns the loaded version. The browser checks that the tab is visible and idle before requesting the version and again before reloading on a mismatch.

## Sources

- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Codex refreshing a login during the rate-limits read: openai/codex at tag `rust-v0.177.3`, `codex-rs/login/src/auth/manager.rs` (`proactive_refresh_reason`, `AuthManager::auth`) and `codex-rs/app-server/src/request_processors/account_processor.rs` (`get_account_rate_limits_response`)
- Antigravity quota: `agy usage --json`
- GitHub Copilot quota: `gh api copilot_internal/user`
- Rules followed: https://raw.githubusercontent.com/beeminder/road/master/AGENTS.md
