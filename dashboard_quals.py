"""Browser interactions, overlapping refreshes and login isolation."""
import datetime as dt
import html
import json
import os
import re
import shlex
import threading
import unittest
from unittest import mock

import quals
from quals import NOW, AGY_FIXTURE, CLAUDE_FIXTURE, FRESH, Home, browser_dom, browser_posts, fake_fetch
import quotidian
import quotidiguts as ud


def inspect_page(cards, checks):
    """Collect values from the rendered page without matching the prose around them."""
    script = """<script>
    const result = document.createElement('output');
    const read = () => {""" + checks + """};
    result.textContent = JSON.stringify(read());
    document.body.append(result);
    </script>"""
    dom = browser_dom(ud.html_page(cards, at=NOW), NOW, script)
    return json.loads(html.unescape(re.search(r'<output>(.*?)</output>', dom, re.S)[1]))


class DashboardQuals(unittest.TestCase):
    def test_short_limit_affects_only_its_models(self):
        """Replicata: Gemini's short limit runs out while the other Antigravity models are available.
        Expectata: the usable group leads. Only Gemini dims, with the correct live wait.
        Resultata if red: the fastest-looking quota can't actually be used, or its neighbor looks blocked."""
        windows, _ = ud.parse_antigravity(AGY_FIXTURE)
        weekly, burst, other, other_burst = windows
        burst.used_pct = 100
        weekly.used_pct = 2
        c = ud.Card("Antigravity", windows, NOW)
        self.assertEqual([r.window for r in ud.priority_rows([c], NOW)[0]], [other, weekly])
        values = inspect_page([c], """
          const rows = [...document.querySelectorAll('.row')];
          rows.forEach(r => r.querySelector('summary').click());
          const states = () => rows.map(r => [getComputedStyle(r.querySelector('.row-meter')).filter,
            r.querySelector('.burst time')?.innerText, r.querySelector('.trend .burst-detail')?.innerText]);
          const before = states();
          Date.now = () => """ + str(int(burst.resets_at.timestamp() * 1000)) + """;
          window.dispatchEvent(new Event('resize'));
          return [before,states()];
        """)
        (a, b), (_, after) = values
        self.assertNotEqual(a[0], b[0])
        self.assertNotEqual(b[0], after[0])
        self.assertIn('4h', b[1])
        self.assertIn('50.00%', a[2])
        self.assertIn('100.00%', b[2])

    def test_shared_burst(self):
        """Replicata: one Claude session ends with both weekly halves still available.
        Expectata: both badges use the same session deadline. Resultata if red: one suggests switching to
        another model that is also blocked, or the weekly deadline is replaced."""
        windows, _ = ud.parse_claude(CLAUDE_FIXTURE)
        windows[0].used_pct = 100
        card = ud.Card("Claude METU", windows, NOW)
        deadlines = inspect_page([card], """
          return [...document.querySelectorAll('.row')].map(r =>
            ['.burst time','.reset time'].map(s => Number(r.querySelector(s)?.dataset.resetsAt)));
        """)
        self.assertEqual(deadlines, [[int(w.resets_at.timestamp()*1000) for w in windows[: 2]]] * 2)

    def test_touch_and_keyboard_descriptions(self):
        """Replicata: tap a Fable bracket twice, use the keyboard on its countdown, then dismiss.
        Expectata: just the relevant help appears, fully onscreen. Escape or an outside tap closes it.
        Resultata if red: native hover is required, a sticky tooltip hides the next control, or focus is lost."""
        card = quals.OutputQuals.claude_card("Claude plan", 10, 16)
        actual = inspect_page([card], """
          const tip = document.querySelector('[role=tooltip]');
          const text = () => tip?.getClientRects().length ? tip.textContent : null;
          const limit = document.querySelector('.fable-limit');
          const reset = document.querySelector('.reset');
          limit.click();
          const box = tip?.getBoundingClientRect();
          const values = [text(), box?.left >= 0 && box.right <= innerWidth, limit.hasAttribute('title')];
          limit.click();
          values.push(text());
          reset.focus();
          values.push(text(),reset.getAttribute('aria-describedby') === tip?.id);
          reset.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));
          values.push(text(),document.activeElement === reset);
          limit.click();
          document.body.click();
          return [...values,text()];
        """)
        self.assertEqual(actual, [ud.L["fable_limit"], True, False, None, ud.local(card.windows[0].resets_at),
                                  True, None, True, None])

    def test_different_services_can_refresh_together(self):
        """Replicata: click both Claude rows and Codex before the first response.
        Expectata: one POST per distinct login. Resultata if red: a global lock drops Codex, or Claude
        credentials are refreshed twice concurrently."""
        c = quals.OutputQuals.claude_card("Claude plan", 10, 16)
        d = quals.OutputQuals.codex_week("OpenAI Codex", 15)
        page = ud.html_page([c, d], at=NOW)
        page = page.replace('</script>', """
        document.querySelectorAll('.row [data-refresh]').forEach(button => button.click());
        </script>""")
        self.assertCountEqual(browser_posts(page, NOW, 1), [ud.refresh_path(s.service) for s in [c, d]])

    def test_slow_reader_does_not_block_another_or_undo_its_update(self):
        """Replicata: hold a Codex read open, then refresh a different login.
        Expectata: second response completes promptly. Both new values survive the later write.
        Resultata if red: independent reads queue behind one another or the slow response undoes the fast one."""
        for path in ("/poll", ud.refresh_path("OpenAI Codex")):
            with self.subTest(path=path):
                self.overlap(path)

    def overlap(self, path):
        slow, fast = "OpenAI Codex", "Codex METU"
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def wait():
            entered.set()
            assert release.wait(8)
            return quals.OutputQuals.codex_week(slow, 37)
        # When polling, read the fast login first. Its second reading must win even
        # when publication of the first one is delayed by a slow unrelated service.
        values = iter([12, 29] if path == "/poll" else [29])
        reads = {fast: lambda: quals.OutputQuals.codex_week(fast, next(values)), slow: wait}
        with Home().env(), mock.patch.object(ud, "readers", return_value=reads), mock.patch.object(ud, "now", return_value=NOW):
            stale = NOW - dt.timedelta(seconds=ud.POLL_S)
            handler = quotidian.make_handler([quals.OutputQuals.codex_week(s, 3) for s in reads], stale)
            results = {}

            def click(service):
                route = path if service == slow else ud.refresh_path(service)
                raw = f"POST {route} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n"
                results[service] = quals.OutputQuals().send(handler, raw.encode())[0]
                if service == fast:
                    done.set()

            a, b = [threading.Thread(target=click, args=(s,)) for s in (slow, fast)]
            a.start()
            self.assertTrue(entered.wait(3))
            b.start()
            try:
                self.assertTrue(done.wait(3))
            finally:
                release.set()
                a.join()
                b.join()
            self.assertEqual(results, {slow: 204, fast: 204})
            body = quals.OutputQuals().send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            for service, pct in ((slow, 37), (fast, 29)):
                [row] = quals.OutputQuals.service_rows(body, service).values()
                self.assertIn(f">{pct}%<", row)

    def test_preempt_login_expiry(self):
        """Replicata: a Claude login will expire before the next scheduled poll.
        Expectata: the official CLI renews only that login. Resultata if red: a near-expired token gets
        rejected in transit or the wrong organization's credentials get renewed."""
        h = Home(metu=False)
        h.write_login(".claude-metu", "OLD", "Claude METU", int((NOW.timestamp()+60)*1000))
        exe = h.fake_claude({"accessToken": "FAKE-METU", "expiresAt": FRESH})
        with h.env(), mock.patch.object(ud, "now", return_value=NOW), mock.patch.object(ud, "fetch_json", fake_fetch):
            for name in ud.CLAUDE_LOGINS:
                self.assertIsNone(ud.claude_card(name).error)
            self.assertEqual(h.claude_runs(), [[exe, os.path.join(h.dir, ".claude-metu")]])

    def test_renewal_targets_the_dashboard_login(self):
        """Replicata: sign-in fails for a dashboard account whose CLI path contains a space.
        Expectata: a copyable command for its specific login, with no provider-supplied text.
        Resultata if red: renewing an account switches the default login or executes an injected command."""
        h = Home()
        with h.env():
            exe = h.fake_claude({}, "cli dir")
            os.environ["PATH"] = os.path.dirname(exe) + os.pathsep + os.environ["PATH"]
            for name, var, folder, cmd in [
                ("Claude METU", "CLAUDE_CONFIG_DIR", ".claude-metu", [exe, "auth", "login"]),
                ("OpenAI Codex", "CODEX_HOME", ".codex-personal", ["codex", "login"]),
            ]:
                page = ud.html_page([ud.Card(name, [], NOW, error="401; $(evil)")], at=NOW)
                code = re.search('<code class="login-command">(.*?)</code>', page)
                self.assertIsNotNone(code)
                self.assertEqual(shlex.split(html.unescape(code[1])), [f"{var}={os.path.join(h.dir, folder)}", *cmd])

    def test_login_deadline_is_not_token_expiration(self):
        """Replicata: a Claude short token is renewed with a longer, separate login deadline.
        Expectata: display the login deadline from the replacement credential, never its access token.
        Resultata if red: the user is asked to log in every few hours or misses the real deadline."""
        h = Home(metu=False)
        h.write_login(".claude-metu", "OLD", "Claude METU", 0)
        until = NOW + dt.timedelta(days=27)
        h.fake_claude({"accessToken": "FAKE-METU", "expiresAt": FRESH,
                       "refreshTokenExpiresAt": int(until.timestamp()*1000)})
        with h.env(), mock.patch.object(ud, "now", return_value=NOW), mock.patch.object(ud, "fetch_json", fake_fetch):
            c = ud.claude_card("Claude METU")
            self.assertIsNone(c.error)
            page = ud.html_page([c], at=NOW)
            self.assertIn(ud.local(until), page)
            self.assertNotIn("FAKE-METU", page)

    def test_codex_permission_and_missing_deadlines(self):
        """Replicata: a short usage value rounds to 100 but Codex still permits use, then reports
        a block and no short reset time. Expectata: follow the provider's actual permission and keep
        the week visible. Resultata if red: an invented wait or the whole account disappears."""
        r = quals.CODEX_FIXTURE
        limits = r["rateLimits"]
        short = dict(limits["primary"], usedPercent=100)
        other = quals.OutputQuals.codex_week("Codex METU", 90)
        for allowed, reset in ((True, short["resetsAt"]), (False, None)):
            with self.subTest(allowed=allowed):
                data = dict(r, ordinaryUsageAllowed=allowed,
                            rateLimits=dict(limits, primary=dict(short, resetsAt=reset)))
                with mock.patch.object(ud, "codex_rate_limits", return_value=(data, ud.TokenUsage())):
                    card = ud.codex_card("OpenAI Codex")
                self.assertIsNone(card.error)
                first, second = ud.priority_rows([card, other], NOW)[0]
                self.assertIs(first.card if allowed else second.card, card)
                row = quals.OutputQuals.rows(ud.html_page([card], at=NOW))["Codex"]
                self.assertIn(">44%<", row)
                self.assertNotIn(f'data-resets-at="{short["resetsAt"]*1000}"', row.split('<details')[0])

    def test_tips_describe_only_the_current_control(self):
        """Replicata: focus the time and then the icon-only bracket with a screen reader.
        Expectata: a named bracket, no cross-talk between rows or stale descriptions after Escape.
        Resultata if red: every control announces the most recently opened tooltip."""
        card = quals.OutputQuals.claude_card("Claude plan", 10, 16)
        values = inspect_page([card], r"""
          const limit = document.querySelector('.fable-limit'), reset = document.querySelector('.reset');
          const described = () => [...document.querySelectorAll('[aria-describedby="tip"]')].map(e=>e.className);
          reset.focus();
          const first = described();
          limit.focus();
          const second = described();
          document.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}));
          return [first,second,described(),!!limit.ariaLabel];
        """)
        self.assertEqual(values, [["reset"], ["fable-limit"], [], True])

    def test_lapsed_reset_count_changes_between_polls(self):
        """Replicata: one of two free resets expires while a tab is open.
        Expectata: both the badge and the detail count drop to one and only one expiry remains.
        Resultata if red: a just-expired reset is offered until the next successful fetch."""
        card = quals.OutputQuals.codex_week("OpenAI Codex", 80)
        card.benefits = ud.Benefits(2, (NOW+dt.timedelta(seconds=5), NOW+dt.timedelta(days=2)))
        values = inspect_page([card], r"""
          document.querySelector('summary').click();
          const read = () => [document.querySelector('.benefits-badge').innerText.match(/\d+/)[0],
            document.querySelector('.benefits-details').innerText.match(/\d+/)[0],
            [...document.querySelectorAll('.benefits-details time')].filter(el=>el.offsetWidth).length];
          const before = read(), now = Date.now();
          Date.now = () => now+6000;
          window.dispatchEvent(new Event('resize'));
          return [before,read()];
        """)
        self.assertEqual(values, [["2", "2", 2], ["1", "1", 1]])

    def test_reject_wrong_account_before_renewal(self):
        """Replicata: a personal Claude token in the METU folder expires.
        Expectata: name the mismatch before invoking Claude. Resultata if red: the wrong login is
        refreshed, then the user is advised to renew an account they did not request."""
        h = Home(metu=False)
        h.write_login(".claude-metu", "WRONG", "Claude plan", 0)
        h.fake_claude({})
        with h.env():
            c = ud.claude_card("Claude METU")
            self.assertIn(ud.CLAUDE_LOGINS["Claude plan"].org, c.error)
            self.assertFalse(os.path.exists(os.path.join(h.dir, "claude.log")))

    def test_usage_without_absolute_spend(self):
        """Replicata: extra usage reports only a percentage.
        Expectata: preserve it without inventing money or consuming a weekly budget.
        Resultata if red: real usage disappears behind an absent amount."""
        data = {"is_enabled": True, "used_credits": None, "utilization": 14.75}
        c = ud.Card("Claude METU", [], NOW, benefits=ud.claude_benefits(data))
        self.assertIn("14.75%", ud.benefits_html(c, NOW)[1])

    def test_quota_without_a_sibling(self):
        """Replicata: Codex reports a lone short quota or a percentage with no window duration.
        Expectata: it remains visible, with the correct account and no second rank.
        Resultata if red: the only reading for a login vanishes, or it invents a weekly deadline."""
        for minutes in (300, None):
            short = dict(quals.CODEX_FIXTURE["rateLimits"]["primary"], windowDurationMins=minutes)
            limits = dict(quals.CODEX_FIXTURE["rateLimits"], primary=short, secondary=None)
            windows, _ = ud.parse_codex(dict(quals.CODEX_FIXTURE, rateLimits=limits))
            card = ud.Card("Codex METU", windows, NOW)
            self.assertFalse(ud.priority_rows([card], NOW)[0])
            with Home().env(), mock.patch.object(ud, "now", return_value=NOW):
                ud.write_dashboard([card])
                with open(ud.html_path()) as snapshot:
                    page = snapshot.read()
            [(label, row)] = quals.OutputQuals.service_rows(page, "Codex METU").items()
            self.assertIn(ud.BAR_META["Codex METU", "168h"][0], label)
            self.assertIn(">12%<", row)

    def test_account_with_credits_and_no_recurring_limit(self):
        """Replicata: Codex returns credits but both recurring windows are null.
        Expectata: its balance, reset and refresh control remain available without a fabricated percent.
        Resultata if red: the whole account disappears or looks like 0% used."""
        limits = dict(quals.CODEX_FIXTURE["rateLimits"], primary=None, secondary=None,
                      credits={"hasCredits": True, "unlimited": False, "balance": "87.512"})
        data = dict(quals.CODEX_FIXTURE, rateLimits=limits)
        with mock.patch.object(ud, "codex_rate_limits", return_value=(data, ud.TokenUsage())):
            card = ud.codex_card("OpenAI Codex")
        self.assertIsNone(card.error)
        rows = quals.OutputQuals.service_rows(ud.html_page([card], at=NOW), card.service)
        self.assertEqual(len(rows), 1)
        row = next(iter(rows.values()))
        self.assertIn("87.512", row)
        self.assertIn('data-count="1"', row)
        self.assertIn(">—<", row)

    def test_codex_short_block_expires(self):
        """Replicata: a denied Codex login has its whole week available after the short reset.
        Expectata: both an open page and a redraw release that timed block, while an undated
        denial remains gray. Resultata if red: the countdown vanishes but nothing becomes usable."""
        windows, _ = ud.parse_codex(quals.CODEX_FIXTURE)
        short, week = windows
        short.used_pct = 100
        card = ud.Card("OpenAI Codex", windows, NOW, allowed=False)
        other = quals.OutputQuals.codex_week("Codex METU", 90)
        other.allowed = False
        values = inspect_page([card, other], """
          const filters = () => Array.from(document.querySelectorAll('.row-meter'),
            e => getComputedStyle(e).filter);
          const before = filters();
          Date.now = () => Number(document.querySelector('.burst time').dataset.resetsAt);
          window.dispatchEvent(new Event('resize'));
          return [before, filters()];
        """)
        self.assertEqual(values[0][0], values[0][1])
        self.assertNotEqual(values[1][0], values[1][1])
        self.assertFalse(ud.waiting(card, short, short.resets_at))
        self.assertTrue(ud.waiting(other, None, short.resets_at))

    def test_renewal_with_nonrelease_extension_folder(self):
        """Replicata: a Claude error and a development extension alongside a numbered installation.
        Expectata: offer the installed executable and keep other rows visible.
        Resultata if red: a folder without a version number crashes the whole dashboard."""
        h = Home()
        with h.env():
            exe = h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-2.3.4/resources/native-binary")
            h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-dev/resources/native-binary")
            page = ud.html_page([ud.Card("Claude plan", [], NOW, error="401")], at=NOW)
            command = re.search('<code class="login-command">(.*?)</code>', page)[1]
            self.assertEqual(os.path.realpath(shlex.split(html.unescape(command))[1]), exe)

    def test_mixed_refresh_outcomes(self):
        """Replicata: two simultaneous refreshes succeed for just one account.
        Expectata: reload to show the successful update, retaining the other account's error.
        Resultata if red: either the new numbers or the error disappears."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in ud.CODEX_LOGINS]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          if (!history.state?.started) {
            history.replaceState({started:true}, "");
            const [fail, ok] = document.querySelectorAll("[data-refresh]");
            window.fetch = async path => ({ok: path === ok.dataset.refresh});
            fail.click();
            ok.click();
          } else {
            document.querySelector("main").dataset.reloaded = true;
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn('data-reloaded="true"', dom)
        rows = list(quals.OutputQuals.rows(dom).values())
        self.assertEqual(["is-refresh-error" in r for r in rows], [True, False])

    def test_duet_error_survives_parallel_refresh(self):
        """Replicata: submit an incomplete Duet amount and simultaneously refresh Codex.
        Expectata: the incorrect value remains available for correction.
        Resultata if red: the successful response reloads away the input."""
        cards = [quals.OutputQuals.codex_week("Codex METU", 20), ud.Card("Claude Duet", [], NOW, error="x")]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          if (!history.state?.started) {
            history.replaceState({started:true}, "");
            window.fetch = async path => ({ok: path !== "/duet"});
            document.querySelector(".duet-btn").click();
            const input = document.querySelector("input");
            input.value = "47/";
            input.dispatchEvent(new KeyboardEvent("keydown", {key:"Enter"}));
            document.querySelector("[data-refresh]").click();
            setTimeout(() => document.body.dataset.edit = document.querySelector("input")?.value, 100);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn('data-edit="47/"', dom)
        self.assertIn("is-duet-error", re.search(r"<input [^>]*>", dom)[0])

    def test_manual_entry_while_provider_is_busy(self):
        """Replicata: start a slow remote refresh and click the editable local Duet percentage.
        Expectata: Duet opens immediately while only the remote button is disabled.
        Resultata if red: waiting for a different service blocks the local entry or hides its draft."""
        cards = [quals.OutputQuals.codex_week("Codex METU", 20), ud.Card("Claude Duet", [], NOW, error="x")]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          window.fetch = () => new Promise(() => {});
          document.querySelector("[data-refresh]").click();
          document.querySelector(".duet-btn").click();
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(len(re.findall(r'<button [^>]*data-refresh=[^>]*disabled', dom)), 1)
        self.assertEqual(len(re.findall(r'<input [^>]*class="duet-input"', dom)), 1)
