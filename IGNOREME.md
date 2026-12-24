[this is all agent-generated]

## Dashboard controls and setup

[Account setup and optional publishing](SHARING.md) covers the settings, the laptop publisher, and the receiver for `/` and `/alice`. The seven sources described below belong to one installation. Another one has the accounts in its own settings, and those of Claude Duet, Antigravity and GitHub Copilot that are ticked there.

"Advanced settings", at the end of the page, has the accounts, whether Fable is worth saving quota for, and which of the other three services to show. A change counts once the button at the form's end is pressed. The server then goes by the new settings, and every visible page reloads within two seconds. A page with an unsaved change of its own doesn't, and pressing its button then takes back what was saved elsewhere in the meantime. The browser in which the button was pressed keeps the settings, in `localStorage`. The server forgets them when it stops. One that has just started has none until a browser that keeps some loads its page.

The header icons restore urgency order, alphabetize, sort by the five-hour countdown, or sort by the countdown on the bar. Drag a name to reorder, or focus it and use ↑ and ↓. Click the countdown on a bar, or the thin bar above it, to set or clear its bell. A tap also opens its tooltip, or closes it if it was open. With a mouse, a tooltip closes when the pointer leaves, even after a click. A due alarm puts the row's name in the tab title and on a button that dismisses it. Keep the tab open. A sleeping tab checks its alarms when it wakes.

Click a graph between its first and its latest reading to draw a dotted line from that point through the latest one. Hover or scrub forward along it for the projected percentage and time. Click past the latest reading to clear it. A graph that ends at its latest reading, such as Duet's or the one of all waste, has nothing to predict and draws no line. Neither does the graph of a used-up quota. With the keyboard, choose a reading with the arrows, press Enter or Space, and press End to inspect the projected endpoint. Order, alarms and projections survive refreshes in the same tab.


# Usage dashboard

Shows how much is used of Claude Duet's credit, two Claude accounts, two Codex accounts, Antigravity (Gemini models, and Claude and GPT models) and GitHub Copilot. `golemetry.py` takes port 8765, opens `http://127.0.0.1:8765/` and stays running. The page tells it the settings, and from then on it reads all seven sources every five minutes. A second start stops at the port, before it touches a login or a file.

Python 3.11+, standard library only. Embeds no secrets. Each login is read on this machine and sent only to its own provider. The two Claude logins and the two Codex logins are the dashboard's own. Each was made by a sign-in in a folder that nothing else uses, and Claude Code and Codex refresh them there.

    python3 golemetry.py   # open http://127.0.0.1:8765/, serve the page's buttons and fetch what its settings name
    python3 -W error quals.py    # no network, no real accounts; needs Google Chrome in /Applications

The browser quals run the page's own script in headless Chrome with sample readings, a frozen clock and a temporary profile. All quals run with throwaway folders in place of the home folder and the project directory, except that the qual for the names of the Keychain items uses the path of the owner's real home folder, because the names depend on it. The server that they start reloads its code from a copy of `golemguts.py`, so the real file can be saved during a run. All but the quals about macOS run as if on Linux, where logins are files. So none of them reaches the Keychain, a login, the live page or its history. The quals about macOS use a stand-in for `security`.

The Duet entry and the history stay in the project directory, and Git ignores them. The page exists only in the server's memory. The server exposes the page, its revision and the two artwork files. Treat the page as private. It includes usage and the accounts' ids, and can contain local paths and provider diagnostics.

Most UI strings live in `L` in `golemguts.py`. New copy starts in Latin, with a comment right above it that has the word TODO and the intended meaning in English.

## One source per service, no fallbacks

| Service | Source | Label | Shows |
|---|---|---|---|
| Claude Duet | `duet.json` in this directory (click the `Claude Duet` `%` / `—` in the browser and type `USED/LIMIT`, e.g. `56.40/500`) | manual | Only the number you typed, dated when you typed it. No OAuth API exposes Duet credit. |
| Claude plan | `GET https://api.anthropic.com/api/oauth/usage` with the dashboard's own Claude Code login for the personal organization, made with `CLAUDE_CONFIG_DIR=~/.claude-personal`. On macOS the login is a Keychain item named `Claude Code-credentials-` plus the first 8 hex digits of the SHA-256 of that folder's exact path, so a trailing slash names a different, empty login. Elsewhere it is `.credentials.json` in the folder. | unofficial | The week as one bar (`Claude`), or, with `prefer_fable`, as two: Fable's against its limit of half the week (`Claude Fable`), and the other models' against the whole week (`Claude non-Fable`). This endpoint is undocumented and can change without notice. |
| Claude METU | The same endpoint with the dashboard's own login for the METU Atlas Group, made with `CLAUDE_CONFIG_DIR=~/.claude-metu` | unofficial | The same for the METU Atlas Group's Team plan (`METU`). |
| OpenAI Codex | `codex app-server`, JSON-RPC `account/rateLimits/read` and `account/usage/read`, started with `CODEX_HOME=~/.codex-personal`: the dashboard's own Codex login for the personal ChatGPT account | official | The weekly limit (`Codex`), which the code calls `168h`. Codex refreshes its own login. |
| Codex METU | The same, started with `CODEX_HOME=~/.codex-metu`: the dashboard's own Codex login for the METU ATLAS Workspace | official | The weekly limit (`METU Codex`). |
| Antigravity | `agy usage --json` (`PATH` or `~/.gemini/bin`) | official | Weekly `Gemini Models` (`Gemini`) and `Claude and GPT models` (`Antigravity Opus/GPT`). |
| GitHub Copilot | `gh api copilot_internal/user` | unofficial | Monthly `premium_interactions` (`Copilot`). Undocumented; can change without notice. |

Neither Claude row reads the login in Claude Code's default folder, `~/.claude`, which `/` → Switch account and a row's switch replace. So the account VS Code is on never changes a row's numbers, only which rows are highlighted and which switches can be clicked. Run no Claude Code sessions in the dashboard's two folders. An access token lasts 8 hours. When one will expire within a polling interval or has already expired, the reader runs `claude -p /usage` with that folder as `CLAUDE_CONFIG_DIR`, which makes Claude Code refresh its own login without a model call (0 turns and 0 tokens on Dec 16), and then reads the new token. `claude` is taken from `PATH`, else from the newest `~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary`. The login itself runs out about four weeks after its browser sign-in, and only another sign-in renews it.

Neither Codex row reads the login in Codex's default folder, `~/.codex`, which the Codex CLI, its VS Code extension and the ChatGPT app share, and which a sign-in from any of them or a row's switch replaces. Each row starts `codex app-server` with its own folder as `CODEX_HOME`. The rate-limits reply names the account it describes (`accountId`, which the protocol marks optional but codex 0.177.3 sent in every reply on Dec 16), and the reader checks it against the settings, so a bar can't show another account's numbers. Run no Codex sessions in the dashboard's two folders.

Codex refreshes each of those logins itself. The rate-limits read goes through Codex's `AuthManager::auth()`, which refreshes a ChatGPT login whose access token has expired or will within 5 minutes, before the read is answered (codex 0.177.3 source). An access token lasts 10 days. On Dec 16 the METU login's token was marked expired: the next dashboard read took 2.3 seconds and left a new token pair in the folder. A refresh replaces the refresh token too, which is why each folder has its own browser sign-in rather than a copy of another folder's login, and why a read gets 60 seconds: Codex allows itself 45 for a refresh, and one that is stopped halfway can lose the login. How long a Codex login lasts before it needs a new sign-in is unknown.

The sign-in command that a row shows is limited to that row's account (`forceLoginOrgUUID` for Claude Code, `forced_chatgpt_workspace_id` for Codex), so the browser can't pick another one. The two Codex folders also have a `config.toml` from Dec 17 that sets the same thing.

The reader starts the app-server with Codex's `plugins` and `remote_plugin` features off (`--disable` on its command line). With them on, Codex downloads plugins into its login folder whenever it starts. On Dec 17 a 3-second run in an empty folder left an unfinished 30 MB copy in its `.tmp`, and the dashboard starts a run every 5 minutes. With both off, twelve reads of each login changed neither folder's size. A Codex that no longer knows one of the two flags refuses to start (`Error: Unknown feature flag: …`, exit code 1), and the error of both Codex rows then ends with those words.

At startup, the terminal prints the local URL. A service that was never read has a row with a `—`, no age, and a refresh icon that turns until its first reading is there. If that fails, the row is tinted red, with the error in the tooltip of its refresh icon and under its triangle. One that fails later keeps its last reading, whose age goes on counting. At first only its refresh icon turns, because the next poll may mend that. The row is tinted red once twelve polls in a row have failed (`PATIENCE`), which takes an hour, or at once if the read after a click on the icon fails. If Anthropic has been asked too often (HTTP 429), there is no failure to look into: the icon turns and can't be clicked until a poll gets an answer. It refused after five reads of one login within 84 seconds, and answered again within seven minutes (Dec 24). Others report the same, and that its `Retry-After` is 0 or missing, so the regular polls try again. When a new login would mend a failure, the row is grayed out at once, with the sign-in command on top. A click on the command copies it. The button on its left end runs it: the provider's page opens in the browser, and after the sign-in the server reads the account. If the command fails, the button turns red and its tooltip says why. "Switching accounts" says more about a sign-in that the server runs.

The providers use different units and do not supply comparable token prices for their quotas. Claude Duet's credit starts over every Friday, according to its page on Dec 13. The dashboard isn't told, so the row has no countdown and no rank, and what expires there isn't counted as waste.

Dropped on purpose: Claude Code's documented status line `rate_limits` data (official, but only as fresh as your last Claude Code request and needs a settings.json change), Codex's session logs in `~/.codex/sessions` (stale by design), and deprecated `gemini-cli`. None is used as a fallback.

## Reading the bars

The dashboard shows usage. Antigravity reports the fraction remaining. For instance, 63.8% left, which the Antigravity extension for VS Code rounds to 64%, is 36.20% used on the dashboard.

The same usage can appear as 49% for Codex, 49.0% for Claude or Copilot, and 49.00% for Antigravity or Duet. Codex reports whole points, and Claude and Copilot report tenths. Antigravity gives a fraction and Duet two amounts, so their percentages are worked out to hundredths. Finer readings retain up to two decimal places. Ranking uses the unrounded values.

A row is one line: the name, three signs, the bar, and the refresh button. The thin bar above the right end of the bar is the five-hour limit, with its countdown to the left of it. In a window up to 900 pixels wide, the bars are below the rest.

The percentage is at the left end of the bar and the countdown at the right end. Each letter changes its color where the end of the fill passes under it, and a tick or the bracket behind a label leaves out the height of its characters. So both stay legible all the time. Hover over a countdown for its reset day, date and time, in the time zone of whoever reads the page.

Two ticks show how much of the period has passed. The solid one stays where it was at the last reading. The taller, translucent tick advances once per second. On a weekly bar 850 pixels wide, as in a window of 1280, five minutes move it less than half a pixel. The extended tips let you see it even when the two positions overlap. The pale stretch from the fill to the solid tick is what an even pace would have used by the last reading, beyond what was used. The notches at the lower edge are the days.

The age beside each refresh icon, or below it in a narrow window, is part of the same button. For Copilot it counts from the provider's snapshot time. For Duet it counts from the saved entry time. It turns orange once 15 minutes (`STALE_S`) have passed since the source was last asked, or since the reading itself if that read failed. In a row that is marked as failed, it's orange at once.

Color on a bar means that its quota can be used now. The bar is gray when the quota or its five-hour limit is used up, or when Codex refuses use. It's tinted red with a dashed outline when the row has an error to show or its last read gave no percentage. If a new login would mend the failure, the row is grayed out instead. The rows of the accounts that Claude Code and Codex are signed in to are tinted, with a strip in the row's color at the edge of the window. The dashboard reads that from those logins themselves.

The default order uses **urgency**, the required pace divided by the days left, in `×/day`. The required pace `p` is the rate that would use up what is left by the reset, as a multiple of the rate that uses 100% in a whole period. Urgency is how fast `p` rises while nothing is used (`dp/dt`). For example, with 60% left halfway through a week (3.5 days left), required pace is 1.2× and urgency is `1.2 / 3.5 = 0.34/day`. A window whose reset has passed and that has something left gets infinite urgency. It sorts to the top with a negative timer (`−2h 10m 5s idle`), longest overdue first. That includes a week that nobody has started yet. With Codex and Antigravity a week's clock starts with the first use after a reset, and until then the countdown runs from the moment the last clock ran out. Codex and Antigravity report such a week as 0% used, with no reset or with one that is a whole week away from every reading, which `rolling` recognizes. A reset that a provider gives at 0% and takes back early doesn't count (Gemini's, from Dec 19 to 20). When a provider starts a used week over early and nobody starts the next one, the countdown runs from the first reading that shows the new week. Both bars of a Claude account count from the same moment, even if only one of them was used. When no reset time is known, a grayed-out `—` takes the countdown's place.

Rows that can't be used right now, because of their five-hour limit or because Codex refuses, come after all that can. Used-up rows come after those, and rows without a percentage or a known reset come last.

### Fable's half of the week

Fable can use at most half of a Claude account's week. The first of the settings, `prefer_fable`, says whether to keep Fable's use apart from the other models'. If not, each Claude account has one bar for its whole week, and the rest of this section doesn't apply. If so, it has two, unless Claude reports no Fable limit for the account: one for Fable, measured against its limit, and one for the other models, measured against the whole week. The orange bracket in the middle of the second one marks where the other models begin to use up Fable's half. To save that half for Fable, stop there.

Tap, focus or hover over either name to see the weekly total and its two parts. With 10% used overall and 16% of the Fable limit used, Fable accounts for 8 points of the week. The other 2 are what the non-Fable bar shows.

Use beyond the orange bracket takes quota from Fable. With 60% on the non-Fable bar, a fifth of Fable's half is gone: the last 20% of the Fable bar and the top 20% of its graph are hatched in pink. The other way round, what Fable has used is hatched in orange at the end of the non-Fable bar and at the top of its graph. A bar's fill still measures the actual use of its own models. For its rank, and for whether it counts as used up, what the others have taken is added to that. The ticks on the Fable bar, the red line on its graph and its projection aim at 100% minus what the others have taken (80% in this example). The ticks and the red line of the other models aim at the bracket, so that Fable gets its half. Only their projection goes on to where the hatching begins. The non-Fable graph draws an orange line at 50%.

### Short limits, free resets, extra usage

The thin bar shows short-term usage. Its countdown is gray, and bold and dark once the limit is used up. While the quota on the large bar is used up, the thin one is gray and faint, because it makes no difference then. Tap for the percentage and the reset time. A fainter one, with a `—` in its tooltip, means that there is no short limit or that its percentage is unknown. A used-up short limit turns the row's bar gray until that limit resets. If Codex says that use is allowed, a five-hour limit that reads 100% doesn't gray the bar, because that number can be rounded up. A week that reads 100% counts as used up all the same. If Codex refuses use although the five-hour limit isn't used up, for instance because of a used-up week, the bar stays gray until a new reading, even after the week's reset has passed. Order is recomputed at the next redraw.

Every row shows a `↺` free-reset pill: grayed out at `↺ 0` when reported zero or `↺ —` when unreported, orange when ≤ 7 days remain until the earliest reset expires, and red when ≤ 1 day remains. Expiry updates the count, tooltip and color live between polls. Claude's `↺ —` pill links directly to Claude's usage settings, because `/api/oauth/usage` doesn't tell the dashboard how many free resets there are. With `?cedar_ember=1` it answers `ineligible_reason: "surface"`: it turns down programs other than Anthropic's own, and the dashboard doesn't pretend to be one.

A free reset makes a row more urgent only if its expiry date is known and comes before the row's own reset, and only while the row has something left. For instance, with 56% left on a week and a reset expiring in 24 hours (1 day), urgency is at least `(0.56 × 168 / 24) / 1`. A second reset expiring in 60 hours (2.5 days) gives at least `(1.56 × 168 / 60) / 2.5` to spend the first refill too. Redeeming a reset can replace the old weekly deadline. Golemetry never redeems one.

Every row also shows an extra-usage pill beside the reset pill (`$0` grayed out for zero dollars or when unreported, `$27.75` for USD spend), linked to the provider's usage/billing page where one exists. Hover or focus for the cap and percentage when supplied.

A provider's holiday promotion needs no setting. When usage counts half, the percentages rise half as fast, and pace and projections follow from them. A projection across the start of the promotion comes out too high, though, and one across its end too low.

## Graphs

Expand a triangle to plot the row's readings. The red line runs from zero at the start of the period to 100% at its reset. For Fable it ends at 100% minus what other models have taken of its half, and for those models at 50%. The colored line connects observations. Where a free reset takes the usage back to 0%, the bold line breaks off and only a thin one goes down. On weekly quotas a faint one shows the week before, moved forward seven days and broken wherever the reset changed. Hover, touch-drag or use the arrow keys, Home and End to show a callout with the time, the usage and the on-pace percentage. Outside the recorded span the usage is a muted `—`, while the pace goes on. Touch scrubbing stays pinned after lifting the finger and is dismissed by scrolling, Escape or a tap elsewhere. When the period is unknown, or the latest reading lies outside it, as in a week that nobody has started, only the observations are plotted, without the red line and the week before. A single one is a dot. Open graphs and the open token table stay open across refreshes in the same tab.

An open graph shares the scale of the bar above it. It ends below the point of the bar that the ticks aim at: the end of the quota, the beginning of the hatching or the orange bracket. Its vertical lines go on from the notches, and its latest reading is right below the solid tick. The level lines are a quarter of the quota apart. Only a graph that would be narrower than 146 pixels goes on beyond that point, to have room for its two dates.

History begins at the first local observation. `history.sqlite` has a row per service, quota and reading with the reset time and the percentage, and rows are never deleted. A year of readings every five minutes, day and night, makes about 80 MB, and a redraw then takes 0.3 to 0.4 seconds (measured with invented readings on Dec 24). A Claude or Codex account goes by its provider's id there. Five-hour limits are left out, unless there is no weekly or monthly limit beside them. What a non-Fable bar shows is worked out from the readings of the week and of Fable's limit, so changing `prefer_fable` leaves no gap in a graph. Until Dec 24, 2026, it was recorded too, in percent of half a week, in the rows with a 1 as `split`. Nothing reads those any more. A graph shows the readings that share the latest one's reset time, or, in a week that nobody has started, those since the last one that had a clock. Codex's reset times vary by a few seconds, so one within a minute of the previous reading's counts as the same. A redraw of cached data adds no samples.

### Waste

The graph at the foot of the page adds up all the quota that went to waste, with a band for each quota in the color of its bar, the largest on top, in the order of the list beside it. Antigravity has two quotas, so it has two bands. Each loss is a step at the end of its UTC day. The unit is a week of quota, whichever provider's: 1 is a whole weekly bar, and Copilot's month of 31 days is 4.43.

Every quota brings in one period's worth per period, whether or not its clock runs. So between two readings, the start of the period moves by some share of a period, and that much quota has come and gone. What wasn't used of it is waste: `max(0, start₂ − start₁ − period₁ × used₁ / 100)`, a time, which the graph shows in weeks. Copilot's period is the month before its reset, whether that has 28 days or 31. For a clock that hasn't started, the start is the time of the reading. That covers a week that ends with something left, the hours in which nobody starts the next one, a week the provider starts over early (no loss if more was used than time had passed), and weeks when the laptop was off. Use that no reading has seen counts as waste too, such as use after the last reading before a reset. So the total can be too high if the dashboard wasn't running then or the computer was asleep. A free reset that leaves the deadline alone is no waste by itself. Whatever is left at that deadline is. A free reset that expires without being used isn't counted. A reading that has use but no reset time is skipped, as if it had never been made.

Claude's week counts as a whole, whatever `prefer_fable` says. Five-hour limits and budgets without a period (Duet) don't count. The `wasted` table in `history.sqlite` has the sum for each quota and UTC day. Its predecessor `waste`, in percent of a bar, has been unused since Dec 24, 2026. Each redraw works out the days from the last one in the table on, and takes the earlier ones from there. The page still grows with every day, by about 410 KB in three years with seven quotas. An account that is taken out of the settings leaves the graph, and its days stay in the table. The public page has no waste graph.

### Tokens

`Total Tokens` at the foot of the page opens a table with each Codex account's actual token totals: the sum over the last seven full UTC days and the lifetime count that Codex reports. A dash means unavailable. Daily data can lag. Neither measure changes the bar percentages or ordering.

## Polling

Each row's button refreshes its source, so rows that share a source update together. Duet's rereads the local file. The server polls by itself, with no tab open. Every ten seconds it looks whether the oldest fetch is five minutes old. So the providers' programs run all day. After a poll that fails as a whole, for instance because the disk is full, it waits five minutes. Visible tabs poll by the same rule, and that brings them the server's newest readings. A tab that was hidden checks for overdue data on return. Concurrent polls share a fetch. Refreshing one source leaves the next full poll on schedule until every source has been refreshed.

## Switching accounts

Each row carries a switch, two opposed arrows beside its pills. It has the row's color and bolder arrows on the rows of the accounts in the settings that Claude Code or Codex is not signed in to, and is grayed out on all others. The public page has none.

A click puts that account's login into the tool's own slot. The slots are Claude Code's Keychain item `Claude Code-credentials` (elsewhere `~/.claude/.credentials.json`) and `~/.codex/auth.json`. The login that was there is parked: moved to a folder of its own, named as the account's dashboard folder plus `-parked` (for Claude on macOS, the Keychain item Claude Code would use for that folder). A refresh replaces a login's refresh token, for Claude Code as for Codex (seen Dec 20: the token changed on refresh), so a login exists in exactly one place and is moved, never copied. Each write is read back before the other copy goes. If a running session renews its login before the parking begins, the renewed one is parked. If it does so while the old one is being parked, the switch is refused, and the renewed login stays in use. The dashboard's own logins take no part, so its bars read the same accounts whichever ones the tools are switched to.

Before anything moves, the parked login is checked in its own folder: Claude Code refreshes it there if it has expired, and Codex answers the rate-limits question from there. When there is no parked login, or it has run out, the click opens the tool's own browser sign-in, limited to that account, which leaves the new login in the parking folder. Then the switch goes on by itself. Until then the login in use stays in use. So the first switch to an account takes one sign-in, except to the account that the tool was signed in to at the start, because the first switch away from it parks its login. The first switch after a login has run out takes one too, which for Claude happens about every four weeks. A sign-in that is abandoned leaves the login in use as it is. For Codex, the parked login that had run out is gone by then: `codex login` revokes and deletes it before the browser opens. A sign-in is given up after 10 minutes, and until then the tab that started it does not poll, unless it is reloaded. What the tool says meanwhile goes to the terminal that runs the dashboard. If no browser opens, the address that Codex prints there can be opened by hand. The one that Claude Code prints leads to a code to paste back into Claude Code, which the dashboard can't do. Run its sign-in in a terminal instead, with `CLAUDE_CONFIG_DIR` set to the parking folder. Then reload the page, since the button stays off while the dashboard waits, and click again. All this goes for the button on a grayed-out row's command as well, except that its sign-in is for the dashboard's own folder, which the command names. After a sign-in in a terminal, click `↻` there and not the button, which would start another sign-in.

The highlight moves with the reload that follows a switch. The page waits with it for other buttons whose request is under way, such as a sign-in for the other tool, and until then the button that worked stays pulsing. It doesn't wait for a poll.

A refused switch turns the button red and says why in its tooltip. The tool stays signed in to the account it had, unless the switch failed after the new login was stored, as when its parked copy can't be removed. Then the tool has the new account already. If the switch stopped after it had parked the login in use, because the tool renewed that login at the same moment or because its slot couldn't be written, a copy stays parked until the next switch away from that account overwrites it. Other tokens in Claude Code's slot, such as an MCP server's, stay. So does the profile that Claude Code caches in `~/.claude.json`, which it corrects by itself when a session starts (seen Dec 20 in a scratch folder). If the login in the slot belongs to an account that isn't in the settings, there is no place to park it, and the switch is refused.

New Claude Code and Codex sessions use the new account at once. For open ones:

- Claude Code 2.1.333 and later doesn't carry a running session over to another account, at least for accounts on which Anthropic has turned this on (one by one, it seems). In the VS Code extension it says "Nothing was sent: this session can't continue on your current sign-in. …", and the way on is a new session, or `/fork`, which goes on in a copy (seen here on Dec 21 with 2.1.353, after the account was changed without the dashboard). In a terminal it asks what to do ("This session belongs to another account…"), since 2.1.337 also with "Continue, and don't ask again for …", and `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` in Claude Code's environment turns the question off. The part about the terminal is from the program's own strings and from reports on GitHub (see Sources). It is not in Anthropic's documentation and was not tried here. For other accounts the session goes on without asking, as it did up to 2.1.332.
- A running Codex session keeps the old account until its token is due for a refresh. Then it says "Your access token could not be refreshed because you have since logged out or signed in to another account. Please sign in again."

A switch by the tool's own means (`/` → Switch account, `codex login`) overwrites the login without parking it, so switching back then takes a sign-in. Signing out by the tool's own means (`/logout`) ends the login for good, so don't do that before a switch.

## Editing the dashboard

Save `golemguts.py` while the dashboard is running. A visible, idle tab checks the local server every two seconds and reloads when the new page is ready. A manual page reload also checks. An open Duet editor, an unsaved change of the settings, a drag or an outstanding request of a button delays automatic reloads.

The server redraws the cached readings and keeps the original polling deadline. To exercise a changed provider reader immediately, click its refresh button. If loading the code or rendering the page fails, the terminal shows the traceback once for that save, and the old version stays. Correct the file and save again. The settings stay in force. Uploads follow the saved code and settings too. Changes to `golemetry.py` and `sharing.py` themselves take effect at a restart. After such a save, and after each further one until the restart, the terminal shows a traceback that ends with `^C; python3` and the path of `golemetry.py`, which is what to type there.

## Known failure modes

- A page without rows: neither the server nor this browser has any settings. Open `http://127.0.0.1:8765/` in the browser that keeps them (`localhost` counts as another site), or fill in the form.
- A page without rows, and a reason beside "Advanced settings": the server didn't take the settings that this browser keeps, for instance because a service was taken out of `golemguts.py`, or because another program held `history.sqlite`. The form shows them. Reload the page, or correct them and press the button. A change to what the settings hold should bring the old ones along.
- A Claude row that shows a sign-in command: its login is missing, has run out, or belongs to another organization than the bar is labeled for. The error under the triangle says which. Click the button on the command's left end, or run the command and then click `↻`. macOS may ask once for permission to read the Keychain item.
- A Claude row whose error says that the token expired and quotes Claude Code: Claude Code was asked for a refresh and didn't do it, for instance because it could not reach its server. The error always ends with the sign-in command, which is needed only if the login itself no longer works.
- `claude auth status` does not refresh an expired token in a folder it has already cached a profile for: given a made-up expired login, Claude Code 2.1.348 made no network connection (Dec 16). `claude -p /usage` does: on Dec 16 it replaced a real login marked expired with a token good for 8 more hours.
- A Codex row that shows a sign-in command: its folder holds no ChatGPT login or one that has run out, the numbers came from another account, or the folder's `config.toml` is malformed. The error names the folder and gives the app-server's own words, or the two account ids. If the words are `failed to load configuration: …`, mend that file, since the command stops at it too. Otherwise click the button on the command's left end, or run the command and then click `↻`. An error naming `None` as the account means that the reply named no account. A new sign-in doesn't mend that, and the row fails until the reader is changed.
- A Codex row with another error that quotes the app-server, such as `failed to fetch codex rate limits: …`: Codex got no usable answer from ChatGPT, for instance because the network was down. The next poll asks again.
- A Codex error with `limitId:` or `rateLimitsByLimitId:` in it means the numbers Codex sent are for a limit other than `codex`, or that the account has a second metered limit, which the dashboard has no bar for. One with `rateLimitReachedType` or `spendControlReached` in it means that Codex gave a reason why usage is blocked without setting `ordinaryUsageAllowed` to false. The reader refuses such a reply, because the reason alone doesn't gray a row out, so the row would look usable. Each of these errors fails that account's row until Codex stops sending such a reply or the reader is taught the new case.
- An error saying the app-server quit without replying ends with what codex wrote on stderr, such as `Error: Unknown feature flag: remote_plugin` after a Codex update drops a flag the reader passes.
- Codex can report that an account has no recurring limits. Its row then looks like that of a service whose first reading failed, with a red tint and a `—`, but nothing is under its triangle, since nothing failed. Its pills and its refresh button still work.
- A switch that is refused with `security -i: … > 4096`: Claude Code's Keychain item is too long for `security`, which takes about 2 KB of JSON and cuts off the rest. So the switch stops before anything is moved. An ordinary login needs about 1,500 of the 4,096 characters. Tokens of many MCP servers can fill the rest.
- A Codex with `cli_auth_credentials_store = "keyring"` keeps its login out of `~/.codex/auth.json`. No Codex row is marked as in use then. A switch writes that file and marks the row, but Codex doesn't read the file and stays on its old account.
- A login in Claude Code's own slot that can't be read, for instance because the Keychain is locked: no row is marked as in use, and every Claude and Codex row has a live switch. The reason is in the terminal, and a click on a Claude row's switch says it too. A click on a Codex row's switch still switches Codex, unless that account is the one in use.
- After the computer's clock ran ahead during a reset, the graph of waste can show several times too much. As soon as the clock is right again, stop the dashboard (otherwise it can write its last readings back), delete the rows of `readings` and `wasted` in `history.sqlite` that lie in the future, and start it again. Once the time of those rows has come, the wrong sums stay.
- `codex login --help` calls the option that limits a sign-in to one account (`-c`) deprecated (0.177.3). If Codex drops it, `forced_chatgpt_workspace_id` belongs into that folder's `config.toml`.
- Antigravity: if `agy` is not signed in, run `agy login` and refresh.
- GitHub Copilot: if `gh` is not signed in, run `gh auth login` and refresh.
- `test_unanswered_usage_has_its_own_deadline` can go red on a very busy machine. It allows two seconds for a run that then took 2.5 (seen Dec 22 at a load average of 600). Alone it passes.

## Every branch in the code

Listed per `AGENTS.md` rule 12, so each can be questioned. Functions without a branch are left out. So are asserts (one that fails puts an error on the row, in the token table or in the terminal, or refuses a Duet entry), numbers held within bounds by `min` and `max`, lookups that may find nothing (`?.` in the script, `.get` with an empty default in Python), and the stylesheet's state rules and media queries.

### golemguts.py: helpers and settings

- `renewed`: a reading from before a reload keeps only the fields that the reloaded classes have.
- `exhausted`: a window without a percentage is never used up.
- `fable_window`: none on a card without a Fable limit.
- `opt_iso`: a null time stays null.
- `used_2dp`: a figure below 100% stops at 99.99%.
- `format_pct`: takes the first number of decimals that loses nothing, from the provider's usual one up to two. On the public page the usual one comes with the upload.
- `configure_accounts`: the rows of an account that was never read go by its `short` name, else by its folder.
- `atomic_write`: a failed write removes its temporary file, if there is one, and goes on failing.
- `fetch_json`: an HTTP error fails with the server's words, as `Throttled` if the status is 429, too many requests.
- `run_cli_json`: the error quotes stderr, or stdout when stderr is empty.
- `make_card`: whatever a reader raises becomes the row's error. A `LoginError` brings its sign-in command along, and a `Throttled` marks the card.

### golemguts.py: logins and switching

- `JsonFile.read`, `KeychainItem.read`: no file, or no item, is no login.
- `ClaudeSlot`: the Keychain on macOS, a file elsewhere. The default folder's item has no suffix. An empty slot holds no login and names no account, and storing one there starts from nothing.
- `CodexSlot.account`: an empty slot, or a login without tokens, names no account.
- `claude_sign_in`: the command says `claude` when the program can't be found.
- `read_claude_login`: no login, or one of another organization, fails with the sign-in command.
- `find_claude`: `claude` on `PATH`, else the one in the newest VS Code extension. An extension folder without a version number in its name is skipped.
- `claude_token`: Claude Code is asked for a new access token only when the old one has run out or will do so within the polling interval. A login that has itself run out fails with the sign-in command instead. An error quotes stderr, or stdout when stderr is empty.
- `active_services`: picks the accounts whose id is in the tool's slot.
- `switch_login`: takes the tool that the account belongs to. The login in its slot is parked if there is one. When the account has no parked login, or one that has run out or belongs to another account, the tool's sign-in runs and the switch is tried once more. Any other failure, such as a login that Claude Code can't refresh, refuses the switch.
- `switch_html`: a button on the rows of accounts that a tool can change to, a grayed-out pill on the others.

### golemguts.py: readers

- `check_extra_usage`: nothing to check without the object. Each of its three amounts is checked if it's there.
- `parse_claude`: the windows are the top-level objects other than `extra_usage` that have the fields `utilization` and `resets_at`. The reset can be null. The shared week lasts from its start to its reset if it has a reset and Claude breaks it down by app, because the breakdown is what gives the start. Otherwise it lasts seven days. The other windows whose name starts with `seven_day_` last seven days. The rest go by `CLAUDE_WINDOW_S`, and an unknown name has no length. Null `limits`, and missing or null shares, count as empty lists. Only a limit with a scope gets a window of its own, seven days long in the group `weekly` and otherwise of unknown length. Its share is checked if it has one. A weekly Fable limit must have the shared week beside it and be half of it.
- `claude_benefits`: nothing without the object, or for an account that has extra usage off and has used none. Without an amount it shows the fraction, if that isn't zero. Amounts are scaled only when the currency and its decimals are both given. Scaled amounts are written with `$` for US dollars and with the code of any other currency, unscaled ones with `units`. Nothing spent, in dollars or without a cap, is the grayed-out `$0`. The cap and the fraction follow an amount if they're there. The cap repeats the amount's `$`, but no other unit.
- `claude_card`: reads the organization's name only for an account without a `short` name.
- `whole_pool`: leaves the Fable limit out.
- `split_pool`: a card without a Fable limit stays as it is. Fable's half gets the week's measured length if both reset together.
- `rolling`: a window at 0% whose reset is its whole length away, or less than a minute short of that, has no reset yet.
- `codex_tokens`: a missing lifetime count or daily list stays unknown.
- `codex_rate_limits`: skips messages until the reply with its own id. No reply in time and an app-server that quits each raise their own error. An error reply that means a missing or lapsed login, and a reply about another account, bring the sign-in command. The workspace's name is asked for only without a `short` name. A failed token count leaves the quota in place. The app-server is stopped in any case, and the cleanup ignores pipes that are already closed.
- `parse_codex`: skips a missing window. One of six hours or less is a short limit. For Claude and Antigravity only the five-hour window is one. A missing reset stays unknown. A window without a length keeps Codex's name for it.
- `codex_benefits`: a missing summary, list of resets or spending cap stays unknown. The number of free resets comes from the summary. From the list come only the dates of available resets of the rate limits. Spending is in dollars if the cap says so, otherwise in credits. A cap can be `unlimited`. Zero spending is grayed out, except in credits with a cap that isn't `unlimited`.
- `codex_card`: a workspace without a name leaves the name open.
- `parse_antigravity`: a missing fraction leaves the percentage unknown.
- `month_duration_s`: only a reset on the first of a month (UTC) has a known period.
- `parse_copilot`: skips unlimited quotas.
- `copilot_benefits`: no overage is the grayed-out `$0`.
- `format_duet_edit`: strips zeros only after a decimal point.
- `readers`: the accounts in the settings, and those of the three single-account services that `other` names.

### golemguts.py: ranking, pills, history, graphs

- `window_start`, `ideal_pct`: unknown unless both the reset and the length are known.
- `urgency`: none at 100%, infinite once the reset has passed. Free resets that expire before the reset count as deadlines too.
- `live_benefits`: free resets that have expired leave the count and the list of dates.
- `benefits_html`: the extra-usage pill is a link where the provider has a page for it, the free-reset pill on Claude rows. An unknown count of free resets is `—`, for which a Claude row's tooltip says where to look, and the page's script doesn't update it. Unknown and zero counts are grayed out. Without an amount the extra-usage pill is a grayed-out `$0`.
- `burst_for`: the short limit of the same model group.
- `wait_end`: a row waits until its used-up short limit resets, if that date is known and was still to come at the reading, unless Codex says that use is allowed. When Codex says it isn't and there's no such date, only a new reading ends the wait.
- `burst_html`: a row without a short limit has the thin bar of one about which nothing is known. Without a percentage it is empty and fainter, with a `—` in its tooltip. The countdown of a used-up one is bold, unless the row's quota is used up as well. Then every thin bar is gray and faint. The date and the countdown need a reset. A used-up short limit that doesn't hold the row up has no countdown.
- `priority_rows`: used-up rows come after the others, with the waiting ones just before them. A row without a percentage, a reset or a length isn't ranked and comes after all of those, and so does a short limit that has a bar of its own.
- `visible_windows`: a short limit gets a bar of its own only when its group has no limit with a longer period.
- `record_history`: skips a missing percentage. A reset within a minute of the last recorded one counts as the same. The graph has the readings up to the card's own that share its reset. For a time without a clock it has those since the last reading that had one.
- `record_waste`: skips short limits, quotas without a period, and readings that have use but no reset. A reading without a clock counts as if its period had just begun. A period of Copilot's is as long as the month that ends with it, any other as long as the quota says. The day's first reading is compared with the last one from before that day, if there is one.
- `previous_week`: only for windows of exactly a week that have a reset. It takes the readings of the week before, except those without a clock or with the current reset, and draws only strokes of two or more.
- `prior_deadlines`: leaves out clocks that were taken back at 0%, clocks last seen before a reading that has use but no reset, and clocks that still run. A clock that ended early counts until the first reading that shows that.
- `disclosure`: no graph without a percentage. A page without a history plots the one reading it has.
- `aim_pct`: the bars that `split_pool` marks, the non-Fable ones, aim at 50%. The others aim at all that their own models can use.
- `_plot`: if the latest reading lies inside the period, before its end, the whole period with the red line and the week before, but no readings from before its start. Otherwise just the readings. A single moment goes in the middle. A reading below the one before it ends the bold line and starts a new one.
- `waste_html`: the axis ends at the first of 1, 2, 5, 10 and so on that holds the total.

### golemguts.py: page and server

- `bar_meta`: Claude and Codex rows are named after their account: by its `short` name, else by what the provider calls it, else by its folder. A Codex window other than the week adds its own name, such as `5h`. A window that the code has no label for, such as Claude's `seven_day_opus`, goes by the provider's name for it, in gray.
- `usual_windows`: the bars that `BAR_META` has for the service.
- `token_table`: only Codex rows, and in the sum only the last seven full days (UTC). A missing count is `—`, and an error gets a line of its own.
- `settings_html`: an entry without a default is required.
- `html_page`: a quota without a reset gets the end of its last clock, if `prior_deadlines` has one. A service without a limit to show, because it was never read or because Codex reports none, has its usual bars, empty. Without fetch times, every reading counts as fetched just now. The public page has plain ages in place of refresh buttons, no pills and no foot. Its colors come from the upload, and its head names its own address instead of the dashboard's.
- `render_row`: a row is marked as failed, used up, in use or waiting. A failed read that the next poll may mend turns the refresh icon instead, and so does a service that was never read. As long as there is no reading, there is no age either, unless the row is marked as failed. The icon can't be clicked after a `Throttled` read. After any failed read, the color of the age goes by the reading's own time. A row without a percentage shows `—` and has neither fill nor ticks. If its icon doesn't turn, it is marked as failed even if the read worked. Without a reset the countdown is a grayed-out `—`. There are ticks, the pale stretch and notches only if both the reset and the length are known. The bracket is on the bars that `split_pool` marks, the non-Fable ones. The Duet percentage is a button. The error appears when there is one, and so does the sign-in command, with the button that runs it.
- `draw_dashboard`: when a tool's own login can't be read, no row is marked as in use, and the terminal has the reason.
- `packet`: a row's short limit is sent along if it has one beside it. A missing reset stays missing.
- `merged`: a failed read keeps the last reading under the new error. In a poll, it uses up one of the twelve failures that the row keeps to itself. So does a provider's refusal to be asked so often, whoever asked, but it never uses up the last one. After any other failure of a click, or when a new login would mend it, it uses up all of them. A read that works brings them back, and a reset within a minute of the last one keeps the old time.
- `Handler._allow_host`: a missing Host header passes (HTTP/1.0). Two of them, or any name but `127.0.0.1`, `localhost` and `[::1]`, are refused.
- `Handler.do_GET`: 404 for an unknown route.
- `Handler.do_POST`: 404 with its name for an unknown route, and 403 without the page's own header. Only `/duet` and `/settings` have a body. One that is missing, too long or cut off is 400. A Duet entry that can't be read is 400 with the reason, and settings with a mistake are 500 with the reason. A poll waits for the one before it. Any other failure is 500 with its words, except a reader's, which becomes the row's error.
- `request_handler`: when a save has just started the code anew, it goes by the settings that the server was told before. `/duet` is a route only while Claude Duet is shown.
- `settle`: after a change of the settings, a service whose last reading failed counts as never read.
- `Handler.update`: a poll does nothing while the oldest fetch is under five minutes old. A service that was never fetched, such as one just added to the settings, counts as the oldest. A reading that a newer one has overtaken is dropped, and so is one that began under other settings.
- `Handler.publish`: drops readings of accounts that have left the settings.

### The page's script

- Graphs. A press outside a graph, or Escape, ends its readout. A row that was open opens again. A graph of a single moment has one date.
- `project`: a dotted line needs a time between the first and the latest reading, a graph that goes on after the latest one, and a latest reading that is below what can be used. Otherwise a choice only takes away the line that was there, for later reloads too. The line ends where it first reaches the right edge, 0% or the level of what can be used.
- Places that the arrow keys reach: each reading, the start of the period if that is before the first reading, and its end if that is after the latest. With a dotted line, the end of that line takes the place of the period's end.
- `show`: the on-pace percentage only where there is a red line. The callout is on the time axis below the plot for a pointer that can hover, and otherwise above the plot, where no hand hides it. It goes inside the plot when the window would cut it off.
- `scrub`: on the dotted line it shows the projected percentage, among the readings the nearest one, and outside them `—`. A graph of a single moment shows its reading wherever the pointer is.
- Pointers: a touch keeps hold of the graph. More than five pixels of sideways movement is not a click. A mouse scrubs whenever it is over the graph. A finger or a pen does so only while the readout is open, and a press opens it. A mouse that leaves ends the readout unless the graph has the keyboard's focus. That focus opens the readout, if a press hasn't already, but not the focus of a mouse click, which the browser gives back along with the tab.
- Keys on a graph: Enter and Space choose, the arrows, Home and End move, and Escape ends the readout.
- `arrange`: by the chosen column, by the saved list after a row was moved, or by urgency if nothing was chosen in this tab. Rows without the chosen countdown, or missing from the list, come last.
- Dragging: only with the main button, and only once the pointer has left the name. Until then it's a click, even by a hand that shakes. The dragged row goes above the row under the pointer if the pointer is in that row's upper half, and below it otherwise. A line marks the place, unless the row is there already. With the pointer below the list, the row goes last. A drop without a line changes nothing. Only ↑ and ↓ move a focused name, up to the ends of the list.
- Alarms: a passed countdown can't be set and shows no bell. A click sets or clears. A due alarm shows once, and the tab's title says so until it is dismissed.
- Tooltips: the text comes from `data-tip`, else from `title`. The tooltip of a name starts with the Fable budgets if its row has them. An element without text gets the tooltip as its name unless it has one. An empty tooltip isn't shown. A mouse opens one when it enters the element, and closes it when it leaves, even after a click. The focus opens one if the keyboard moved it there, but not after a mouse click, when the browser gives the focus back along with the tab. A click or tap opens one too, and a second one, one elsewhere or Escape closes it. While one is open that way, a mouse that passes over other elements changes nothing. The reason for a refused Duet amount stays open until the entry closes, whatever is clicked in it and whichever other button fails. Links and buttons keep their own click, which also closes an open tooltip, and a clicked link loses the focus. Everywhere else Enter and Space count as a click. The tooltip goes below when there's no room above.
- `fmtHms`: a minus sign for the past, and no leading zero units. All numbers but the first take the room of two digits.
- `tick`: the words after the countdown on a bar and in its tooltip depend on whether it has passed. Free resets that have expired leave the count and the tooltip of their pill. The pill is gray at zero, red in the last day and orange in the last seven. A row's bar is gray until its wait ends. An age takes the stale color 15 minutes after the last fetch. An open tooltip is kept up to date. A due poll starts if the page is on the dashboard's own server, the tab is visible, no button's request is under way, no Duet entry is open and no row is being dragged.
- Requests: the refresh buttons, the switches and the Duet percentage work only on the dashboard's own server, not on the public page or in a saved copy. The button that runs a sign-in command is treated like a switch. A request turns off the buttons that send the same one until it fails or the page reloads. One that gets no answer counts as failed. A failed poll marks all refresh buttons, any other failure its own. The tooltip of a button that a click marked gives the reason, and opens right away if no click or refused amount keeps another one open. Until then a refresh button's tooltip has the error that its row shows, if any. When the texts change, an open tooltip of one of these buttons is placed anew. The mark outlasts a reload as long as its button is on the page. After a request that worked, the page reloads. On the dashboard's own server, a visible page also reloads after a saved change of the code or the settings, unless its check for one fails. Both wait until no Duet entry is open, no row is being dragged, no button's request is under way and no change of the settings is unsaved in the open section, but not for a poll. The public page reloads every five minutes, though not in the middle of a drag.
- The settings: the button sends the whole form, unless a required entry is empty. An entry without text is left out. The browser keeps what the server has accepted. A refusal shows its reason beside the title. `×` takes out the account it belongs to. When the page loads, the form shows the server's settings. If the server has none and this browser has some, it shows those, and they are sent. The button works only on the dashboard's own server.
- The Duet entry: Escape or a click elsewhere closes it, though not while it is being saved. Enter saves, but a second Enter meanwhile does nothing. An entry that fails stays open, shakes and shows the reason in a tooltip.

### golemetry.py

- `make_handler`: the code is loaded again only when `golemguts.py`, `golemetry.py` or `sharing.py` was saved since the last look. `sharing.py` may be missing. If loading fails, or if the new code can't draw the page, the old code stays in place. If `golemetry.py` or `sharing.py` itself was saved, the terminal shows the command for the restart.
- `poll_forever`: a failed poll is printed, and the next one comes five minutes later.
- `main`: uploads start only if there is a `publish.json`. Ctrl-C ends the server quietly. The port is given back in any case. The file's last lines run `main` only when it is started as a program, not when the quals import it.

### sharing.py

- `check_access`: a malformed path name or key is refused.
- `publish`: an HTTP error fails with the receiver's words, any other reply than 204 only with its status.
- `start`: a failed upload is printed, and the next one still runs.
- `unpack`: refuses whatever isn't an upload in the expected form. An unknown percentage, reset or length stays unknown. A row may have a short limit or be one itself. The length of a short limit has to be known.
- `receiver`: refuses two paths with one key. A visit gets the picture, the icon or the page. A path that isn't registered is 404, for uploads too, and so is a page before its first upload. An upload must be a PUT (405), have the path's key (403), say that it is JSON (415), and have a sensible size (413). One that is cut off is 400, and a bad one is 400 with the reason.

## Put off

None of this needs an answer from the human now.

1. [PUB] The public page, `/` and `/alice`, has run only on this machine. To go live it needs a host with Python 3.11 or later and a DNS record. It leaves out services that haven't been read since `golemetry.py` was started, and a week that nobody has started has no countdown there if its last reset passed before the first upload. When Claude starts a week over early in which only one half was used, the bar of the other half counts from an older reset there.
2. [PUB] A finger that starts to scroll on a row's name moves the row instead, because the whole name is the handle. On the laptop nobody notices, and the public page is where phones would. A way out is to let a finger scroll there too, and sort only by the icons above the rows.
3. [PUB] With uploads on, `poll_forever` and the loop in `sharing.start` both poll every five minutes. They share a fetch, but one loop would do.
4. The quals' sample accounts still have the names of the human's own, such as METU. Give them neutral ones, such as Team, right after the human's next commit and in a commit of its own, because that changes about 370 lines. Three comments in `quals.py` about generalizing them go too. `test_keychain_items_are_the_ones_claude_code_made` keeps the real folder names, because the names of the Keychain items depend on them.
5. Claude Duet's credit ends on January 8. After that, ask whether its row and the code for it can go. Unticking it in the settings hides the row at any time.

## Settled

On Dec 23 a panel of six agents, three to a question, decided the open questions that used to be listed here. None of them saw the others' answers. These things stay as they are:

- Claude Duet's row has no countdown. Its number is typed in by hand, so with one the row would be overdue after each reset, and on top of the list, until somebody types a new number.
- The dashboard reads only logins of its own, also for people with one account per tool. A bar that followed a tool's own login would fail after every switch, because the reader compares the account's id with the settings.
- The last three boxes of the settings pick which of Claude Duet, Antigravity and Copilot to show (`other` in the code). An agent added that without being asked. Without it, whoever lacks one of the three has a failing row forever.
- Quota that a bar's own models can't use any more, because the others have used it, is `lost` in the code and "unusable" in `README.md`. The code also has `usable`, for the rest, and the two would be easy to mix up.
- Names in the code that agents chose and nobody approved: `golemguts` (what `golemetry.py` is a wrapper for), service (one account at one provider), card (one reading of a service), as-of (the time at which its numbers were true), burst, benefits, cap (on extra usage), pool, lost (quota that a bar's own models can't use any more), aim (the usage at which an even pace arrives at the reset), `others_pct` (what the models other than Fable have used of a week), `shown` (in the database: what each bar has shown), `wasted` (its table of waste, in weeks), budget, sweep, plans, trend, slug, packet, receiver, parked, slot, `settled` (the server has settings), `edition` (what a page was drawn from: the code and the settings), `lone` (in uploads: a short limit that has a row of its own), `patience` (how many more failures a row keeps to itself), `derived` (a bar that is worked out from two readings), `throttled` (the provider has been asked too often), and the routes `/switch/<service>`, `/sign-in/<service>` and `/settings`. The code defines each where it first uses it. Renaming is cheapest before anybody publishes, since uploads and a column of `history.sqlite` (`service`) depend on some of them.
- "idle" after a negative countdown. The word is the human's, and the tooltip is there to explain it.
- `parse_claude` checks the rows of `seven_day_breakdown`, which nothing uses. When they change, the Claude rows keep their last reading, and the error says what is different.
- A free reset that expires without being used isn't counted as waste. The graph is about quota that comes every period, and the pill's color and the order of the rows warn before a reset expires.

## Sources

- [Codex reset behavior and replacement deadlines](https://help.openai.com/en/articles/20001498-how-resets-work-in-codex)
- [Codex account protocol, including token usage, limits, credits and reset inventory](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/app-server-protocol/src/protocol/v2/account.rs)
- [Claude Code login deadlines](https://code.claude.com/docs/en/authentication#check-when-a-stored-login-ends)
- [Claude limit resets](https://support.claude.com/en/articles/17007452-what-is-a-limit-reset)
- [Claude's holiday promotion, Dec 21 to Jan 3](https://support.claude.com/en/articles/19096155-holiday-2026-usage-promotion)
- [GitHub user billing report and required access](https://docs.github.com/en/rest/billing/usage#get-billing-ai-credit-usage-report-for-a-user)
- Claude `/api/oauth/usage` request and response shape (open-source monitor): https://raw.githubusercontent.com/jens-duttke/usage-monitor-for-claude/main/usage_monitor_for_claude/api.py
- The limit on reads of `/api/oauth/usage`, about five in quick succession per login, as others observed it: [anthropics/claude-code#31637](https://github.com/anthropics/claude-code/issues/31637) and [#30930](https://github.com/anthropics/claude-code/issues/30930)
- Claude Code status line `rate_limits` (the official alternative): https://code.claude.com/docs/en/statusline
- Codex `account/rateLimits/read`: openai/codex `codex-rs/app-server-protocol/src/protocol/v2/account.rs`, `codex-rs/app-server-protocol/src/protocol/common.rs`, `codex-rs/app-server/README.md`; underlying URL `/backend-api/wham/usage` in `codex-rs/backend-client/src/client/rate_limit_resets.rs`
- Codex refreshing a login during the rate-limits read: openai/codex at tag `rust-v0.177.3`, `codex-rs/login/src/auth/manager.rs` (`proactive_refresh_reason`, `AuthManager::auth`) and `codex-rs/app-server/src/request_processors/account_processor.rs` (`get_account_rate_limits_response`)
- What a running Claude Code session does when its login changes: reports in [anthropics/claude-code#113656](https://github.com/anthropics/claude-code/issues/113656), [realiti4/claude-swap#637](https://github.com/realiti4/claude-swap/issues/637) and [AlexCherrypi/claude-account-switcher#6](https://github.com/AlexCherrypi/claude-account-switcher/pull/6)
- Antigravity quota: `agy usage --json`
- GitHub Copilot quota: `gh api copilot_internal/user`
