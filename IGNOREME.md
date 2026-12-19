[this is all agent-generated]


# Usage dashboard

Shows usage from seven sources including Claude Duet credit, your Claude plan and your METU Atlas Group seat (each non-Fable and Fable), Codex on your own ChatGPT plan and on your METU ATLAS Workspace seat, Antigravity (both Gemini models and Claude/GPT models), and GitHub Copilot. Fetches all seven, writes `dashboard.html` in the project directory, opens `http://127.0.0.1:8765/`, and stays running so the refresh button and inline `Claude Duet` entry work with zero command-line parameters.

Python 3.11+, standard library only. Embeds no secrets. Each CLI's login is read on your machine and sent only to that CLI's own server. The two Claude logins are the dashboard's own, made and refreshed by Claude Code. The two Codex logins are the dashboard's own too, made and refreshed by Codex.

    python3 quotidian.py   # fetch all seven, open http://127.0.0.1:8765/, serve refresh/Duet edits
    python3 -W error quals.py    # no network, no real accounts; needs Google Chrome in /Applications

The browser quals run the page's own script in headless Chrome with sample readings, a frozen clock and a temporary profile. They check the live durations, the stale color, the five-minute poll, and percentage placement at two bar widths, including collisions with the ticks. They also cover graph navigation, touch and keyboard help, overlapping requests, and the expiry of free resets.

The generated page, manual Duet entry and usage history stay in the project directory. Git ignores `dashboard.html`, `duet.json` and `history.sqlite` including its journal files. Old `assumptions.json` files are left untouched. The server exposes the page, its revision and the two artwork files. Treat the page as private. It includes usage and can contain local login paths and provider diagnostics.

Most UI strings live in `L` in `quotidiguts.py`. New copy starts in Latin with the intended meaning in the preceding comment.

## One source per service, no fallbacks

| Service | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `duet.json` in this directory (click the `Claude Duet` `%` / `—` in the browser and type `USED/LIMIT`, e.g. `56.40/500`) | manual | Only the number you typed, dated when you typed it. No OAuth API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with the dashboard's own Claude Code login for the personal organization, made with `CLAUDE_CONFIG_DIR=/Users/dreeves/.claude-personal` (macOS Keychain item `Claude Code-credentials-b3dbe950`: the suffix is the first 8 hex digits of the SHA-256 of that exact path, so a trailing slash names a different, empty login; elsewhere `~/.claude-personal/.credentials.json`) | unofficial | HTML ranks non-Fable and Fable against half of the shared week each. This endpoint is undocumented and can change without notice. |
| Claude METU | The same endpoint with the dashboard's own login for the METU Atlas Group, made with `CLAUDE_CONFIG_DIR=/Users/dreeves/.claude-metu` (Keychain item `Claude Code-credentials-00d451fd`; elsewhere `~/.claude-metu/.credentials.json`) | unofficial | The same two halves as Claude plan, for the METU Atlas Group's Team plan. |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read` and `account/usage/read`, started with `CODEX_HOME=~/.codex-personal`: the dashboard's own Codex login for the personal ChatGPT account | official | `168h` (`Codex`). Codex refreshes its own login. |
| Codex METU | The same, started with `CODEX_HOME=~/.codex-metu`: the dashboard's own Codex login for the METU ATLAS Workspace | official | `168h` (`METU Codex`). |
| Antigravity | `agy usage --json` (`PATH` or `~/.gemini/bin`) | official | Weekly `Gemini Models` (`Gemini`) and `Claude and GPT models` (`Antigravity Opus/GPT`). |
| GitHub Copilot | `gh api copilot_internal/user` | unofficial | Monthly `premium_interactions` (`Copilot`). Undocumented; can change without notice. |

Neither Claude row reads the login in Claude Code's default folder, `~/.claude`, which `/` → Switch account replaces, so the account VS Code is on never changes a row. Run no Claude Code sessions in the dashboard's two folders. An access token lasts 8 hours. When one will expire within a polling interval or has already expired, the reader runs `claude -p /usage` with that folder as `CLAUDE_CONFIG_DIR`, which makes Claude Code refresh its own login without a model call (0 turns and 0 tokens on Dec 16), and then reads the new token. `claude` is taken from `PATH`, else from the newest `~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary`. The stored login has a separate deadline. Expand either row to see that deadline when available and to copy a sign-in command for that specific folder. Browser sign-in still requires the account holder.

Neither Codex row reads the login in Codex's default folder, `~/.codex`, which the Codex CLI, its VS Code extension and the ChatGPT app share, and which signing in from any of them replaces. Each row starts `codex app-server` with its own folder as `CODEX_HOME`. The rate-limits reply names the account it describes (`accountId`, which the protocol marks optional but codex 0.177.3 sent in every reply on Dec 16), and the reader checks it against `CODEX_LOGINS`, so a bar can't show another account's numbers. Run no Codex sessions in the dashboard's two folders.

Codex refreshes each of those logins itself. The rate-limits read goes through Codex's `AuthManager::auth()`, which refreshes a ChatGPT login whose access token has expired or will within 5 minutes, before the read is answered (codex 0.177.3 source). An access token lasts 10 days. On Dec 16 the METU login's token was marked expired: the next dashboard read took 2.3 seconds and left a new token pair in the folder. A refresh replaces the refresh token too, which is why each folder has its own browser sign-in rather than a copy of another folder's login. How long a Codex login lasts before it needs a new sign-in is unknown.

Each of the two folders has a `config.toml`, which is machine setup and not in the repo. It sets `forced_chatgpt_workspace_id`, so `codex login` asks the sign-in page for that account alone (`allowed_workspace_id` in the sign-in URL). Without it a sign-in can pick the wrong account, which the account check then reports. To remake a folder, write its `config.toml` before signing in, with that row's account id from `CODEX_LOGINS`:

    forced_chatgpt_workspace_id = "<account id>"

The reader starts the app-server with Codex's `plugins` and `remote_plugin` features off (`--disable` on its command line). With them on, Codex downloads plugins into its login folder whenever it starts. On Dec 17 a 3-second run in an empty folder left an unfinished 30 MB copy in its `.tmp`, and the dashboard starts a run every 5 minutes. With both off, twelve reads of each login changed neither folder's size. A Codex that no longer knows either flag refuses to start (`Error: Unknown feature flag: …`, exit code 1), and both Codex rows then show those words.

At startup, the terminal prints the local URL on stdout and each failed service with its error on stderr. A failed fetch also marks the affected bars with `—` and stores the error in `data-error`. When the server stops, the exit code is 1 if any service failed at startup and 0 otherwise.

The providers use different units and do not supply comparable token prices for their quotas. The manual Duet entry has no reset time.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), Codex's session logs in `~/.codex/sessions` (stale by design), and deprecated `gemini-cli`. None is used as a fallback.

## Reading the bars

The dashboard shows usage. Antigravity reports the fraction remaining. For instance, 63.8% left rounds to 64% in the extension and corresponds to 36.20% used on the dashboard.

The same usage can appear as 49% for Claude or Codex, 49.0% for Copilot, and 49.00% for Antigravity or Duet. These reflect the observed reporting increments and the ratios available for Antigravity and Duet. Finer readings retain up to two decimal places. Ranking uses the unrounded values.

Tap, focus or hover over either Claude label to see the weekly total and the two budgets. With 10% used overall and 16% of the Fable limit used, Fable accounts for 8 points of the week. The other 2 points use 4% of the non-Fable budget. At 120% on Claude non-Fable, pink stripes cover the last 20% of the Fable bar. Solid orange still measures actual Fable use. The space between the two is available for Fable.

The orange bracket marks 100% on Claude non-Fable. Spending beyond it takes quota from Fable. Orange stripes show how far non-Fable usage leads the solid tick. You can still reach 100% Fable until pink stripes appear on the Fable bar. Tap the bracket for the explanation. Tap it again, tap outside or press Escape to dismiss.

The percentage sits just inside the right edge of the colored fill. If it won't fit between the ticks and the edges, it sits just beyond the fill. Hover over the bar for stronger contrast. Hover over a countdown for its reset day, date and Pacific time. The age beneath each refresh icon is part of the same button. For Copilot it counts from the provider's snapshot time when available. For Duet it counts from the saved entry time.

The solid tick stays at the time of that reading. The taller, translucent tick advances once per second. On a weekly bar 540 pixels wide, five minutes moves it about a quarter of a pixel. The extended tips let you see it even when the two positions overlap.

The default order uses the fraction of spendable quota left divided by the fraction of the window left. For example, with 60% left halfway through a week, you need to use 1.2× the normal pace.

Expand a triangle to plot this row's readings. The red line runs from zero at the start to 100% at reset. The colored line connects observations. Drag, point or use arrow keys, Home and End to see their Pacific times and actual and on-pace percentages. A dot alone means one observation. For an unknown period or a provider estimate outside the observed range, only observations are plotted. The graph and footer remember their open state across refreshes in the same tab.

History begins at the first local observation. SQLite stores the service, quota, split status, reset time, reading time and percentage. Entries remain on disk across restarts. A new reset time or a change between pooled and split budgets starts a separate series. A redraw of cached data adds no samples.

The small ring shows short-term usage. Tap for the percentage and deadline. A timed block grays the affected meter and adds a countdown. The wait clears at the deadline. Ordering is recomputed at the next redraw. Explicit permission from Codex takes precedence over a rounded 100%. A denial with no known deadline stays in effect until a new reading.

A ↺ badge counts available Codex resets. Expand for the reported expiry dates or a reported zero. The count can include resets without dates. Expiry removes the corresponding item even between polls. Claude's usage settings are linked from either row because the usage response examined did not report an inventory.

Only known expiries before the current deadline raise priority. For instance, with 56% left on a week and a reset expiring in 24 hours, the required pace is at least 0.56 × 168 / 24. A second reset expiring in 60 hours requires at least 1.56 × 168 / 60 to spend the first refill too. Redeeming a reset can replace the old weekly deadline. Quotidian never redeems one.

Extra usage appears beside the account name. Each Claude row shows the same account expense. Expand for the cap or percentage when supplied. Codex paid balances carry a ◈ and stay separate from spending and free resets. Copilot overage uses the provider's units.

The footer compares actual Codex token totals. The recent total covers the previous seven completed UTC dates. The fraction shows the number of reported dates, including explicit zeroes. The other column gives the reported lifetime count. A dash means unavailable. Daily data can lag. Neither measure changes the bar percentages or ordering.

Each row refreshes its source. Claude non-Fable and Claude Fable update together, as do Gemini and Antigravity Opus/GPT. Duet rereads the local file. A row's age turns the stale color once its source's last fetch is `STALE_S` (15 minutes) old.

Visible tabs poll every five minutes, counted from the oldest fetch. A tab that was hidden checks for overdue data on return. Concurrent polls share a fetch. Refreshing one source leaves the next full poll on schedule until every source has been refreshed.

## Editing the dashboard

Save `quotidiguts.py` while the dashboard is running. A visible, idle tab checks the local server every two seconds and reloads when the new page is ready. A manual page reload also checks the source. An open Duet editor or an outstanding request delays automatic reloads.

The server redraws the cached readings and keeps the original polling deadline. To exercise a changed provider reader immediately, click its refresh button. If loading the code or rendering the page fails, the terminal shows the traceback once for that save. Correct the file and save again. Changes to the launcher, `quotidian.py`, still require a restart.

## Known failure modes

- Claude plan or Claude METU: an error saying the login expired and Claude Code did not refresh it means the login itself ran out, about four weeks after its browser sign-in, or Claude Code could not reach the sign-in server. Run the command the error gives (`CLAUDE_CONFIG_DIR=<that folder> <claude> auth login`), pick that row's organization in the browser, then click `↻`. macOS may ask once for permission to read the Keychain item.
- `claude auth status` does not refresh an expired token in a folder it has already cached a profile for: given a made-up expired login, Claude Code 2.1.348 made no network connection (Dec 16). `claude -p /usage` does: on Dec 16 it replaced a real login marked expired with a token good for 8 more hours.
- Claude plan or Claude METU: an error naming two organization UUIDs means that folder's login belongs to another organization than its bars are labeled for: the browser sign-in picked the wrong one. Sign that folder in again, then click `↻`.
- Codex or METU Codex: an error giving a `CODEX_HOME` folder and the app-server's own words, such as `codex account authentication required to read rate limits`, usually means that folder's login is missing or has lapsed. A malformed `config.toml` gives the same kind of error, in its own words. Run the command the error ends with (`CODEX_HOME=<that folder> codex login`), then click `↻`. The folder's `config.toml` limits the sign-in to that row's account.
- Codex or METU Codex: an error naming two account ids means that folder's login belongs to another account than its bar is labeled for. Sign that folder in again, then click `↻`.
- Codex or METU Codex: an error saying a login folder is missing ends with the commands that make it. Write the folder's `config.toml` (above) before the sign-in.
- Codex or METU Codex: an error naming `None` as the account means the rate-limits reply named no account. The protocol marks the field optional and the backend supplies it, so this can happen to one account alone. That row fails until the reader is changed.
- Codex or METU Codex: an error saying the app-server quit without replying ends with what codex wrote on stderr, such as `Error: Unknown feature flag: remote_plugin` after a Codex update drops a flag the reader passes.
- Codex can return no recurring windows. An empty meter keeps available account details and refresh accessible.
- Antigravity: if `agy` is not signed in, run `agy login` and refresh.
- GitHub Copilot: if `gh` is not signed in, run `gh auth login` and refresh.

## Every branch in the code

Listed per `AGENTS.md` rule 12, so each can be questioned:

1. `make_card` / `fetch_json` / `opt_iso` / `atomic_write`: HTTP errors and any service-reader exception become that service's error card; null timestamps pass through as `None`; `atomic_write` removes temp files on any failure before re-raising.
2. `read_claude_login` uses the Keychain on macOS and the folder credentials file elsewhere. It checks the organization on every read. `claude_token` asks the CLI for a renewal only when the access deadline falls within one polling interval, then verifies the stored credential again. A reported refresh-token deadline supplies the login date. `find_claude` searches PATH and numbered extension releases, newest first. A missing executable is fatal to renewal but leaves the rest of the dashboard accessible.
3. `parse_claude` reads windows with `utilization` and `resets_at`. Each bar uses the tenths in `utilization_precise`, or `percent_precise` for a scoped limit, because the whole-number fields round up (38 for 37.4). A missing precise field, or one more than a point from its whole number, fails loudly. It marks `five_hour` as a burst and uses seven days for `seven_day_*`. A reported start in `seven_day_breakdown` supplies the exact weekly duration. Scoped limits get their own windows. Matching weekly shares must be numeric. For enabled `extra_usage` with spend, limit and utilization, `check_extra_usage` checks those numbers and any currency precision.
4. `parse_codex` skips null windows. A null reset or duration stays unknown. Only known durations of up to 360 minutes are short. Windows of unknown length keep their provider key and account label. Invalid numbers, nonpositive durations and malformed optional objects fail that account's read.
5. `codex_rate_limits` has no branch per login. It asserts the login's folder exists and starts the app-server with that folder as `CODEX_HOME` and its plugin features off. It skips notifications/server requests until integer reply id arrives, EOF raises `codex_eof` followed by the end of the app-server's stderr, deadline raises `TimeoutError`. An error reply is quoted beside the folder, and the reply's `accountId` must be the one `CODEX_LOGINS` expects. Cleanup kills the app-server, then closes its stdin before waiting for its stdout to end. A `codex` launcher such as npm's (`stdio: "inherit"`, which can't pass on a SIGKILL) leaves the real app-server running with the pipes open, and that app-server exits when its stdin closes.
6. `parse_antigravity`: missing `remaining_fraction` stays `None` (rendered as an error row, not hidden); `5h` buckets are marked `burst`.
7. `parse_copilot` skips unlimited snapshots and uses the latest timestamp among the limited snapshots, or fetch time when none is dated. `month_duration_s` calculates a UTC calendar month only for resets on day 1.
8. `visible_windows` puts short limits on the matching longer bar, or shows a standalone reading when no such bar exists. `priority_rows` leaves standalone short limits and readings without a usage, reset or duration unranked. `required_pace` has no value for exhausted or elapsed windows. It takes the highest pace required by the scheduled reset and earlier unexpired credits. Blocked accounts follow the usable ones, then exhausted accounts. Earlier scheduled resets break pace ties.
9. The page script's `fmtHms`, the only duration formatter (the server leaves every live duration empty), clamps past countdowns to zero, omits leading zero units and keeps inner zeros. `used_2dp` normalizes negative zero and caps rounded percentages below exhaustion at 99.99%. `format_pct` starts at the source's usual precision and keeps additional decimal places up to hundredths if rounding to fewer places would change the displayed value.
10. `render_row` marks exhaustion at usage plus loss of 100% or more. An absent usage gets a dash. An empty card keeps its mapped rows. The reset countdown requires a date and pace ticks require a period. Only Duet gets an editable percentage. The client updates ages each second and marks the source stale after `STALE_S`. A local file has no server to handle refresh or Duet edits. Enter submits an open edit, Escape or blur cancels it, and a pending save holds the edit until accepted or returned for correction.
11. The server rejects non-loopback or duplicate Host headers. Known GET paths return the revision or a no-store file, with 404 for a missing file and 500 on a read failure. Unknown paths return 404. POST requests require `X-Refresh: 1`. Only Duet reads a body. It requires a single numeric length from 1 to 64 bytes, a complete payload and a valid USED/LIMIT pair. Invalid payloads produce 400. Write failures produce 500. The launcher accepts no arguments and serves until interrupted.
12. `parse_claude` checks a Fable weekly limit has a shared week and any reported allowance is 50%. `dashboard_card` passes non-Claude services through and splits each Claude login only when Fable is present. The existing exhaustion checks in ranking and HTML count usage plus lost quota. Only a positive loss adds the `lost` class, which outlines a percentage beyond the fill so it stays legible over the hatching. When the weekly total has no corresponding Fable reading, `bar_meta` labels the unsplit pool with its login's label in `CLAUDE_LOGINS`.
13. The browser starts a due poll only when online, visible and idle. Failures wait a full interval. Manual refresh marks only buttons sharing a path as busy. A failed poll marks every affected row. A manual failure marks its own source. Navigation needs a successful write, no pending requests and no Duet draft. Tab history keeps failed row indicators across a successful sibling refresh.
14. Manual requests fetch a single service. Polls and Duet saves share a lock for full reads. Only an automatic poll may use a still-fresh snapshot. A Duet save writes its file before reading services. Each CLI read holds its own login lock. A monotonic timestamp keeps a delayed poll from replacing a newer manual reading. Only a successful page write updates the in-memory cache.
15. `render_row` adds the bracket only to a non-Fable reading with a matching Fable window. `fable_marks` checks for a reading inside a current window with Fable still available. Ahead of pace the stripes run from the solid tick to the displayed fill. The bracket always has the same hover text: non-Fable use beyond 100% reduces what Fable can use.

16. After verifying the Codex account id, the app-server gets at most three more seconds within the existing deadline for the token request. A failed or malformed response produces a separate diagnostic. An absent lifetime or missing daily series stays unknown. Only reported dates inside the previous seven UTC days contribute to the sum and coverage. The footer iterates over Codex accounts only.
17. `tick` measures each percentage with its padding. A tick crossing the outside position pushes that position right. A tick crossing the inside position pushes it left. The inside position wins when the whole number fits. The Duet editor follows the number and stops at the left edge of the bar.
18. `dispatch` checks the source modification time. When it changes, `reload_source` checks again under the write lock to avoid duplicate work across tabs. Only a successful redraw replaces the handler. Pending writes use the current handler. `GET /revision` returns the loaded version. The browser checks that the tab is visible and idle before requesting the version and again before reloading on a mismatch.
19. `dashboard_card` shares the observed week duration between Claude halves with the same reset. `record_history` skips missing percentages. Its key separates the unsplit weekly budget from the non-Fable half. The chart selects the same reset and drops readings before the period. Outside the stated period it shows only actual samples. A single untimed observation sits in the center. The scale expands for overage. The ideal line and caption require known, applicable endpoints.
20. The graph initializes from the last observation. Pointer selection advances at the midpoint between samples. Mouse exit or blur restores the last sample. Only navigation keys move the selection, clamped to the observed range. Tab history reopens only previously expanded rows.
21. `burst_for` matches by model group within one login. `waiting` respects explicit permission. A full short window with a known future deadline dims the meter until reset. An undated denial stays gray. The ring requires a known short percentage beside a longer bar. A known date supplies its tooltip and expanded countdown. Only a timed block also shows the wait in the header.
22. Tooltip handlers skip empty hints and name icon-only triggers. Only the active trigger describes itself through the tooltip. Mouse entry and exit act while unpinned. Focus shows help. Enter or space activates a trigger. Tapping the same one again or tapping elsewhere dismisses it, as do Escape, blur, scrolling and resizing. Tooltips stay within the viewport and prefer space above the trigger.
23. `login_html` adds diagnostics for errors and dates where known. Commands use the relevant login folder for Claude or Codex, the installed Antigravity executable or the GitHub CLI. Missing programs can leave a command unavailable. Clipboard failure leaves the command selectable.
24. `codex_benefits` accepts an optional count and an optional list. Only dated, available Codex resets affect urgency. `live_benefits` drops elapsed dates. The browser removes each expired date once, decreases the count, updates the tooltip and dismisses it when active. A positive count gets a badge. A known zero stays in the details. Claude gets a link to the provider's inventory.
25. `claude_benefits` skips disabled, unused extras. A percentage alone remains meaningful. Scaling requires both currency and decimal precision. The cap and utilization appear when present. Codex shows a known paid credit balance or unlimited status separately from individual spending and cap. Copilot shows a reported overage when positive or permitted. Only reported values get badges and details.

## Sources

- [Codex reset behavior and replacement deadlines](https://help.openai.com/en/articles/20001498-how-resets-work-in-codex)
- [Codex account protocol, including token usage, limits, credits and reset inventory](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/app-server-protocol/src/protocol/v2/account.rs)
- [Claude Code login deadlines](https://code.claude.com/docs/en/authentication#check-when-a-stored-login-ends)
- [Claude limit resets](https://support.claude.com/en/articles/17007452-what-is-a-limit-reset)
- [GitHub user billing report and required access](https://docs.github.com/en/rest/billing/usage#get-billing-ai-credit-usage-report-for-a-user)
- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Codex refreshing a login during the rate-limits read: openai/codex at tag `rust-v0.177.3`, `codex-rs/login/src/auth/manager.rs` (`proactive_refresh_reason`, `AuthManager::auth`) and `codex-rs/app-server/src/request_processors/account_processor.rs` (`get_account_rate_limits_response`)
- Antigravity quota: `agy usage --json`
- GitHub Copilot quota: `gh api copilot_internal/user`
- Rules followed: https://raw.githubusercontent.com/beeminder/road/master/AGENTS.md
