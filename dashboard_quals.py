"""Browser interactions, overlapping refreshes and login isolation."""
import contextlib
import dataclasses
import datetime as dt
import html
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest import mock

import quals
from quals import NOW, AGY_FIXTURE, CLAUDE_FIXTURE, FRESH, Home, browser_dom, browser_posts, fake_fetch
import golemetry
import golemguts as ud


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


def inspect_window(page, checks):
    """Like inspect_page, but `checks` can change the window's size and the time. The page is in a frame, `view` is that
    frame's window, and `at(width, height, seconds)` sets its size and the seconds that have passed since NOW."""
    script = """<iframe></iframe><output></output><script>
    const frame = document.querySelector('iframe'), view = frame.contentWindow, doc = frame.contentDocument;
    const start = Date.now();
    function at(width, height, seconds = 0) {
      frame.style.cssText = `border:0;width:${width}px;height:${height}px`;
      view.Date.now = () => start + 1000 * seconds;
      view.dispatchEvent(new view.Event('resize'));
    }
    doc.open();
    at(760, 800);
    doc.write(""" + json.dumps(page).replace("<", "\\u003c") + """);
    doc.close();
    at(760, 800);
    document.querySelector('output').textContent = JSON.stringify((() => {""" + checks + """})());
    </script>"""
    dom = browser_dom("<!doctype html><html><head><script></script></head><body></body></html>", NOW, script)
    return json.loads(html.unescape(re.search(r'<output>(.*?)</output>', dom, re.S)[1]))


# For the scripts of inspect_page: the contrast between two colors, each a list of layers from the bottom up, and the
# colors in a CSS value.
CONTRAST = r"""
          const canvas = document.createElement('canvas').getContext('2d', {willReadFrequently: true});
          function luminance(layers) {
            for (const color of layers) {
              canvas.fillStyle = color;
              canvas.fillRect(0, 0, 1, 1);
            }
            const [r, g, b] = [...canvas.getImageData(0, 0, 1, 1).data].map(c => c / 255)
              .map(c => c <= .04045 ? c / 12.92 : ((c + .055) / 1.055) ** 2.4);
            return .2126 * r + .7152 * g + .0722 * b;
          }
          function contrast(a, b) {
            const [dark, light] = [luminance(a), luminance(b)].sort((x, y) => x - y);
            return (light + .05) / (dark + .05);
          }
          const colors = value => value.match(/(rgba?|color)\([^()]*\)/g) ?? [];
"""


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
            r.querySelector('.burst time')?.innerText, r.querySelector('.burst')?.dataset.tip]);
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
        self.assertEqual(actual, [ud.L["fable_limit"], True, False, None,
                                  quals.reset_tooltip(card.windows[0].resets_at, "reset_tip"),
                                  True, None, True, None])

    def test_mouse_shows_a_tooltip_only_while_it_is_there(self):
        """Replicata: move the mouse over a countdown and away again, then over the bracket and away, then a finger over the
        countdown. Click the countdown, as for an alarm. Repeat the first two moves. Go to another tab and come back, which
        gives the countdown the focus again. Press Enter on it, and move the mouse over the bracket and away.
        Expectata: a tooltip is there as long as the mouse is, before and after the click. Neither a finger that passes nor
        the way back opens one. The mouse leaves the one that Enter has opened alone.
        Resultata if red: the mouse gets no explanation of anything, or after a click on a countdown none of anything else.
        Or it takes away what somebody has opened with the keyboard."""
        shown = inspect_page([quals.OutputQuals.claude_card("Claude plan", 10, 16)], """
          const tip = document.getElementById('tip'), reset = document.querySelector('.reset'), limit = document.querySelector('.fable-limit');
          function pass(el, pointerType) {
            return ['pointerenter', 'pointerleave'].map(type => {
              el.dispatchEvent(new PointerEvent(type, {pointerType}));
              return tip.hidden ? null : [reset, limit].findIndex(el => el.dataset.tip === tip.textContent);
            });
          }
          const free = [pass(reset, 'mouse'), pass(limit, 'mouse'), pass(reset, 'touch')];
          reset.click();
          const clicked = [pass(reset, 'mouse'), pass(limit, 'mouse')];
          reset.focus({focusVisible: false});
          const back = document.activeElement === reset && tip.hidden;
          reset.click();
          return [...free, ...clicked, back, pass(limit, 'mouse')];
        """)
        self.assertEqual(shown, [[0, None], [1, None], [None, None], [0, None], [1, None], True, [0, 0]])

    def test_open_tooltip_keeps_up_with_the_clock(self):
        """Replicata: leave the tooltip of a countdown open until the reset has passed.
        Expectata: it then says so. Resultata if red: it goes on promising a reset that is over."""
        before, after, now = inspect_page([quals.OutputQuals.claude_card("Claude plan", 10, 16)], """
          const tip = document.getElementById('tip'), reset = document.querySelector('.reset');
          reset.focus();
          const before = tip.textContent;
          Date.now = () => 1000 + Number(reset.querySelector('time').dataset.resetsAt);
          document.dispatchEvent(new Event('visibilitychange'));
          return [before, tip.textContent, reset.dataset.tip];
        """)
        self.assertNotEqual(before, after)
        self.assertEqual(after, now)

    def test_tooltip_scrolls_with_its_control(self):
        """Replicata: scroll down a little. Tab to a countdown that is out of view, so that the browser scrolls it into view.
        Expectata: its tooltip is right above it, before and after that scroll.
        Resultata if red: the scroll closes the tooltip that the focus has just opened, or the tooltip stays behind. Or on
        a scrolled page every tooltip is somewhere else than what it describes."""
        card = quals.OutputQuals.claude_card("Claude plan", 10, 16)
        shown, scrolled, before, after = inspect_page([card], """
          document.body.style.paddingBottom = '3000px';
          const tip = document.querySelector('[role=tooltip]'), reset = document.querySelector('.reset');
          const gap = () => Math.round(reset.getBoundingClientRect().top - tip.getBoundingClientRect().bottom);
          scrollTo(0, 20);
          reset.focus({preventScroll: true});
          const before = gap();
          scrollTo(0, 40);
          window.dispatchEvent(new Event('scroll'));
          return [!tip.hidden, scrollY, before, gap()];
        """)
        self.assertEqual([shown, scrolled, after], [True, 40, before])
        self.assertTrue(0 <= before < 20, before)

    def test_tooltip_fits_beside_a_scrollbar(self):
        """Replicata: with scrollbars that take up space, as on Windows, open the page in a narrow window that it doesn't
        fit in from top to bottom. Tab to a countdown at the right end of a bar.
        Expectata: its tooltip is beside the scrollbar, at any width.
        Resultata if red: the tooltip reaches under the scrollbar, and as long as it is open, there is a second scrollbar along
        the bottom."""
        page = ud.html_page([quals.OutputQuals.claude_card("Claude plan", 10, 16)], at=NOW).replace(
            "</head>", "<style>::-webkit-scrollbar { width: 15px; height: 15px; }</style></head>")
        bar, wider = inspect_window(page, """
          const root = doc.documentElement, wider = [];
          for (const width of [320, 390, 500, 600, 700, 740, 800]) {
            at(width, 100);
            doc.querySelector('.reset').blur();
            doc.querySelector('.reset').focus();
            if (doc.getElementById('tip').hidden || root.scrollWidth > root.clientWidth) wider.push(width);
          }
          return [view.innerWidth - root.clientWidth, wider];
        """)
        self.assertEqual((bar, wider), (15, []))

    def test_rows_stay_put_while_the_seconds_run(self):
        """Replicata: open the dashboard in a window between 320 and 600 pixels wide, with an alarm set on one five-hour
        countdown and not on the others. Watch it for a minute.
        Expectata: no row moves, whether or not Fable has bars of its own, also on the public page.
        Resultata if red: when the seconds go from two digits to one, a countdown fits beside the pills, and ten seconds
        later it goes back to a line of its own. Everything below it jumps, twice a minute."""
        cards = [ud.Card("Claude plan", ud.parse_claude(CLAUDE_FIXTURE)[0], NOW), ud.Card("Claude METU", ud.parse_claude(quals.METU_FIXTURE)[0], NOW),
                 ud.Card("Antigravity", ud.parse_antigravity(AGY_FIXTURE)[0], NOW), ud.Card("OpenAI Codex", ud.parse_codex(quals.CODEX_FIXTURE)[0], NOW),
                 ud.Card("Codex METU", ud.parse_codex(quals.CODEX_METU_FIXTURE)[0], NOW)]
        self.addCleanup(ud.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        for preference, options in ((True, {}), (False, {}), (False, dict(public_url="https://example.org/"))):
            ud.configure_accounts(**quals.ACCOUNTS, prefer_fable=preference)
            with self.subTest(prefer_fable=preference, **options):
                clocks, jumps = inspect_window(ud.html_page(cards, at=NOW, **options), """
                  const clocks = [...doc.querySelectorAll('.burst time')], jumps = [];
                  clocks[1].parentElement.click();
                  for (let width = 320; width <= 600; width += 10) {
                    // The countdowns are at 59 and at 9 seconds, and at 9 minutes and 9 seconds.
                    const places = [1, 51, 3051].map(s => {
                      at(width, 800, s);
                      return Array.from(doc.querySelectorAll('.row'), row => row.offsetTop).join();
                    });
                    if (new Set(places).size > 1) jumps.push(width);
                  }
                  return [clocks.length, jumps];
                """)
                self.assertGreater(clocks, 4)
                self.assertEqual(jumps, [])

    def test_five_hours_that_have_not_started_take_no_line_of_their_own(self):
        """Replicata: open the dashboard 390 pixels wide while METU Codex's five hours haven't started, so that its ring has no
        countdown. Then open it while METU Codex has no five-hour limit.
        Expectata: each time the row is as tall as it is without its ring.
        Resultata if red: the ring is on a line of its own, for the room that a countdown would need."""
        week = quals.OutputQuals.codex_week("Codex METU", 38)
        idle = dataclasses.replace(week, windows=[ud.Window("5h", 0.0, None, 5 * 3600, burst=True), *week.windows])
        for card in (idle, week):
            with self.subTest(windows=len(card.windows)):
                self.assertEqual(*inspect_window(ud.html_page([card], at=NOW), """
                  at(390, 800);
                  const row = doc.querySelector('.row'), height = row.offsetHeight;
                  row.querySelector('.burst').remove();
                  return [height, row.offsetHeight];
                """))

    def test_row_without_a_five_hour_limit_has_a_fainter_ring(self):
        """Replicata: open the dashboard with Codex, whose five hours are at 0%, with Copilot, which has no such limit, and with
        METU Codex, which has no other limit. Click each ring.
        Expectata: Copilot's ring is right below Codex's but thinner. Its tooltip has no percentage, and the click sets no
        alarm. METU Codex's ring has the percentage of its bar.
        Resultata if red: something seems to be missing on Copilot's row. Or it looks as if it had five hours that nobody has
        used. Or a ring says that it knows of no limit, on the very row of that limit."""
        week = quals.OutputQuals.codex_week("OpenAI Codex", 35)
        short = ud.Window("5h", 0.0, None, 5 * 3600, burst=True)
        [empty, none, lone] = inspect_page([
            dataclasses.replace(week, windows=[short, *week.windows]),
            ud.Card("GitHub Copilot", ud.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW),
            ud.Card("Codex METU", [dataclasses.replace(short, used_pct=12, resets_at=NOW + dt.timedelta(hours=3))], NOW)], """
          return ['Codex', 'Copilot', 'METU Codex · 5h'].map(name => {
            const row = [...document.querySelectorAll('.row')].find(row => row.querySelector('.name').textContent === name);
            const ring = row.querySelector('.burst'), {left, width} = ring.firstElementChild.getBoundingClientRect();
            const hole = parseFloat(getComputedStyle(ring.firstElementChild).maskImage.match(/([0-9.]+)%/)[1]);
            ring.click();
            return {place: [left, width], hole, tip: ring.dataset.tip, alarm: ring.ariaPressed};
          });
        """)
        self.assertEqual(empty["place"], none["place"])
        self.assertGreater(none["hole"], empty["hole"])
        self.assertIn("0%", empty["tip"])
        self.assertNotIn("%", none["tip"])
        self.assertIsNone(none["alarm"])
        self.assertIn("12%", lone["tip"])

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
            handler = golemetry.make_handler([quals.OutputQuals.codex_week(s, 3) for s in reads], stale)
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
        Expectata: the official CLI renews only that login, and the token never leaks into HTML.
        Resultata if red: a near-expired token gets rejected in transit, the wrong org is renewed,
        or a credential appears in the rendered page."""
        h = Home(metu=False)
        h.write_login(".claude-metu", "OLD", "Claude METU", int((NOW.timestamp()+60)*1000))
        exe = h.fake_claude({"accessToken": "FAKE-METU", "expiresAt": FRESH})
        with h.env(), mock.patch.object(ud, "now", return_value=NOW), mock.patch.object(ud, "fetch_json", fake_fetch):
            cards = [ud.claude_card(name) for name in ud.CLAUDE_LOGINS]
            for card in cards:
                self.assertIsNone(card.error)
            self.assertEqual(h.claude_runs(), [[exe, os.path.join(h.dir, ".claude-metu")]])
            self.assertNotIn("FAKE-METU", ud.html_page(cards, at=NOW))

    def test_fable_quota_lost_to_other_models_is_hatched(self):
        """Replicata: METU's week is 75.2% used with Fable at 40% of its half, so non-Fable stands at
        110.4%, which is 10.4 points past the orange bracket, as on the dashboard on Dec 20. A Codex week
        is on the page too.
        Expectata: the last 10.4% of the Fable bar is hatched, flush with its right end, beside an orange fill
        still 40% wide. No line of the hatching stands out from the empty bar as much as the fill does. The
        non-Fable bar and the Codex bar have none.
        Resultata if red: nothing on the Fable bar shows that part of it can no longer be used, which is
        the loss the bracket warns about, or the loss outshouts the use beside it, which is hideous."""
        claude = quals.OutputQuals.claude_card("Claude METU", 75.2, 40)
        codex = quals.OutputQuals.codex_week("OpenAI Codex", 50)
        values = inspect_page([claude, codex], CONTRAST + r"""
          return [...document.querySelectorAll('.row')].map(r => {
            const clip = r.querySelector('.clip'), lost = getComputedStyle(clip, '::before'), fill = r.querySelector('.fill');
            const bare = getComputedStyle(clip).backgroundColor, from = (...layers) => contrast([bare], [bare, ...layers]);
            return [r.querySelector('.name').innerText.trim(), parseFloat(lost.width) / clip.clientWidth || 0,
                    Math.max(...colors(lost.backgroundImage).map(c => from(c))), from(getComputedStyle(fill).backgroundColor),
                    lost.right, fill.offsetWidth / clip.clientWidth];
          });
        """)
        rows = {name: rest for name, *rest in values}
        fable, other = (ud.BAR_META["Claude METU", name][0] for name in ("Fable weekly", "seven_day"))
        lost, line, fill, right, filled = rows[fable]
        self.assertAlmostEqual(lost, 0.104, places=2)
        self.assertIsNotNone(line, "no hatching")
        self.assertTrue(1.5 < line < fill, (line, fill))
        self.assertEqual(right, "0px")
        self.assertAlmostEqual(filled, 0.40, places=2)
        self.assertEqual([rows[label][0] for label in (other, "Codex")], [0, 0])

    def test_non_fable_bar_runs_past_its_bracket(self):
        """Replicata: halfway through the week, METU's non-Fable use stands at 110.4% and the personal plan's
        at 60%.
        Expectata: METU's pink fill runs past the orange bracket by the 10.4 points taken from Fable, and the
        pace tick is halfway to the bracket. The personal plan's bracket stands at the end of its bar.
        Resultata if red: a bar that is over looks the same as one that has just reached the bracket (asked
        Dec 20 and 22)."""
        cards = [quals.OutputQuals.claude_card("Claude METU", 75.2, 40), quals.OutputQuals.claude_card("Claude plan", 50, 40)]
        values = inspect_page(cards, """
          return [...document.querySelectorAll('.row:has(.fable-limit)')].map(r => {
            const box = s => r.querySelector(s).getBoundingClientRect(), bar = box('.clip');
            const at = x => (x - bar.left) / bar.width, bracket = box('.fable-limit'), tick = box('.now');
            return [at((bracket.left + bracket.right) / 2), at(box('.fill').right), at((tick.left + tick.right) / 2)];
          });
        """)
        for (bracket, filled, tick), used in zip(sorted(values), (110.4, 60), strict=True):
            with self.subTest(used=used):
                self.assertAlmostEqual(filled / bracket, used / 100, places=2)
                self.assertAlmostEqual(tick / bracket, 0.5, places=2)
        self.assertAlmostEqual(max(values)[0], 1, places=2)

    def test_graph_hatches_the_lost_top_of_a_fable_week(self):
        """Replicata: METU's week is 75.2% used with Fable at 40% of its half, so 10.4% of the Fable bar is
        hatched as lost. Open each row's graph.
        Expectata: the top 10.4% of the Fable graph, from the 100% line down and across its whole width, has
        the bar's hatching. The non-Fable graph has none.
        Resultata if red: the graph shows the whole range up to 100% as reachable while the bar above it
        shows the end as lost, as in the screenshot of Dec 20."""
        card = quals.OutputQuals.claude_card("Claude METU", 75.2, 40)
        values = inspect_page([card], """
          return [...document.querySelectorAll('.row')].map(r => {
            r.querySelector('summary').click();
            const plot = r.querySelector('.plot').getBoundingClientRect(), lost = r.querySelector('.plot .lost');
            const box = lost.getBoundingClientRect(), paint = s => [s.backgroundImage, s.backgroundColor];
            return [r.querySelector('.name').innerText.trim(), box.height / plot.height, box.top - plot.top,
                    box.width / plot.width, paint(getComputedStyle(lost)),
                    paint(getComputedStyle(r.querySelector('.clip'), '::before'))];
          });
        """)
        rows = {name: rest for name, *rest in values}
        fable, other = (ud.BAR_META["Claude METU", name][0] for name in ("Fable weekly", "seven_day"))
        height, top, width, paint, bar_paint = rows[fable]
        self.assertAlmostEqual(height, 0.104, places=2)
        self.assertAlmostEqual(top, 0, delta=0.5)
        self.assertAlmostEqual(width, 1, places=2)
        self.assertEqual(paint, bar_paint)
        self.assertEqual(rows[other][0], 0)

    def test_pace_aims_at_what_fable_can_still_use(self):
        """Replicata: halfway through METU's week, other models have taken 10.4% of Fable's half. Open the
        Fable graph and move to its right edge.
        Expectata: on pace means using up the remaining 89.6% by the reset. The red line ends there, at the
        lower edge of the hatching, the readout says 89.6%, and the bar's tick stands at half of that.
        Resultata if red: the pace asks for quota that Fable can no longer use."""
        card = quals.OutputQuals.claude_card("Claude METU", 75.2, 40)
        level, readout, tick = inspect_page([card], """
          const row = [...document.querySelectorAll('.row')].find(r => !r.querySelector('.fable-limit'));
          row.querySelector('summary').click();
          const plot = row.querySelector('.plot'), box = s => row.querySelector(s).getBoundingClientRect();
          plot.focus();
          plot.dispatchEvent(new KeyboardEvent('keydown', {key: 'End'}));
          const bar = box('.clip'), now = box('.now');
          return [Number(plot.querySelector('.target').getAttribute('y2')), plot.querySelector('.pace-key').textContent,
                  ((now.left + now.right) / 2 - bar.left) / bar.width];
        """)
        self.assertAlmostEqual(level, 10.4, places=2)
        self.assertEqual(readout, "89.6%")
        self.assertAlmostEqual(tick, 0.448, places=2)

    def test_graph_marks_the_bracket_level(self):
        """Replicata: METU's week is 75.2% used with Fable at 40% of its half, so non-Fable stands at
        110.4%, past the orange bracket at 100%. A Codex week is on the page too. Open each row's graph.
        Expectata: the non-Fable graph draws a horizontal line in the bracket's color at its 100% level,
        which is 100/110.4 of the way up, across its whole width. The Fable and Codex graphs draw none.
        Resultata if red: the graph doesn't show where non-Fable use starts taking Fable's quota, which
        is what the bracket on the bar above it marks."""
        cards = [quals.OutputQuals.claude_card("Claude METU", 75.2, 40), quals.OutputQuals.codex_week("OpenAI Codex", 50)]
        values = inspect_page(cards, """
          return [...document.querySelectorAll('.row')].map(r => {
            r.querySelector('summary').click();
            const plot = r.querySelector('.plot').getBoundingClientRect(), line = r.querySelector('.plot .limit');
            const box = line.getBoundingClientRect(), style = getComputedStyle(line), bracket = r.querySelector('.fable-limit');
            return [r.querySelector('.name').innerText.trim(), parseFloat(style.borderTopWidth),
                    (box.top + box.height / 2 - plot.top) / plot.height, box.width / plot.width, style.borderTopColor,
                    bracket && getComputedStyle(bracket, '::before').borderTopColor];
          });
        """)
        rows = {name: rest for name, *rest in values}
        fable, other = (ud.BAR_META["Claude METU", name][0] for name in ("Fable weekly", "seven_day"))
        thick, level, width, color, bracket_color = rows[other]
        self.assertGreater(thick, 0)
        self.assertAlmostEqual(level, 1 - 100 / 110.4, places=2)
        self.assertAlmostEqual(width, 1, places=2)
        self.assertEqual(color, bracket_color)
        self.assertEqual([rows[label][0] for label in (fable, "Codex")], [0, 0])

    def test_labels_stay_put_and_legible_on_the_bar(self):
        """Replicata: view bars from empty to overfull at desktop and phone widths, including one spent by other
        models, one blocked by its short limit, an idle one and an untimed one.
        Expectata: the percentage always starts at the left end of the bar and the countdown always ends at
        the right end, and they don't touch. The part of a label that the fill has passed contrasts with the
        fill, the rest contrasts with the track, also on the lines of the hatching for lost quota, and the two
        parts meet exactly where the fill ends. Ticks and the bracket pass behind the labels, whose outline has the
        color of what is behind them: of the fill, the track or the gaps in the hatching.
        Resultata if red: a label wanders, or can't be read while the end of the fill is passing it."""
        def codex(used, days, **state):
            reset = None if days is None else NOW + dt.timedelta(days=days, hours=23)
            return ud.Card("OpenAI Codex", [ud.Window("168h", used, reset, 7 * 86400)], NOW,
                           account_name=f"{used} {days} {state}", **state)
        cards = [codex(used, 6) for used in (0, 1, 4, 50, 88, 95, 100)]
        cards += [codex(94, 6, allowed=False), codex(94, -4), codex(94, None),
                  ud.Card("Claude Duet", [ud.Window("credit", 5, None, edit_value="25/500")], NOW),
                  quals.OutputQuals.claude_card("Claude METU", 75.2, 40), quals.OutputQuals.claude_card("Claude plan", 100, 4)]
        count, wrong = inspect_page(cards, CONTRAST + r"""
          const wrong = [], rows = document.querySelectorAll('.row');
          for (const width of [550, 218]) for (const row of rows) {
            const complain = (...what) => wrong.push([row.querySelector('.name').innerText.trim(), width, ...what]);
            row.querySelector('.row-meter').style.width = width + 'px';
            const track = row.querySelector('.clip'), fill = row.querySelector('.fill');
            const bar = track.getBoundingClientRect(), edge = fill.getBoundingClientRect().right;
            const lost = getComputedStyle(track, '::before'), hatched = bar.right - parseFloat(lost.width);
            const [pct, clock] = ['.pct', '.reset'].map(s => {
              const label = row.querySelector('.row-meter ' + s), box = label.getBoundingClientRect();
              const text = document.createRange();
              text.selectNodeContents(label);
              // Where a copy starts and ends, once cut. An element as wide as the cut measures it.
              const span = copy => {
                const left = box.left + parseFloat(copy.left), width = parseFloat(copy.width);
                const [, , right, , cutLeft] = copy.clipPath.match(/calc\(.*?\)|[-\w.%]+/g);
                const [a, b] = [cutLeft, right].map(cut => {
                  const probe = label.appendChild(document.createElement('div'));
                  probe.style.cssText = `position:absolute;width:${cut.replaceAll('100%', width + 'px')}`;
                  const size = Math.min(probe.getBoundingClientRect().width, width);
                  probe.remove();
                  return size;
                });
                return [left + a, Math.max(left + a, left + width - b)];
              };
              const words = text.getBoundingClientRect();
              for (const mark of row.querySelectorAll('.now, .ghost, .fable-limit'))
                if (Number(getComputedStyle(label).zIndex) <= Number(getComputedStyle(mark).zIndex)) complain(s, 'under', mark.className);
              for (const [pseudo, behind] of [['::before', track], ['::after', fill]]) {
                const copy = getComputedStyle(label, pseudo), [from, to] = span(copy);
                const start = box.left + parseFloat(copy.left), within = x => Math.max(start, Math.min(x, start + parseFloat(copy.width)));
                const due = pseudo === '::before' ? [within(edge), within(Infinity)] : [start, within(edge)];
                if (!copy.content.startsWith(JSON.stringify(label.innerText))) complain(s, pseudo, copy.content);
                if (Math.abs(start + parseFloat(copy.paddingLeft) - words.left) > .6) complain(s, pseudo, 'off by', start + 6 - words.left);
                // Every color that the copy lies on. The gaps in the hatching are the one closest to the track.
                const bare = getComputedStyle(behind).backgroundColor, on = [[bare]];
                if (pseudo === '::before' && to > Math.max(from, hatched))
                  on.unshift(...colors(lost.backgroundImage).map(c => [bare, c]).sort((a, b) => contrast([bare], a) - contrast([bare], b)));
                if (Math.min(...on.map(under => contrast([copy.color], under))) < 4.5) complain(s, pseudo, 'contrast');
                if (contrast([copy.webkitTextStrokeColor], on[0]) > 1.01 || !parseFloat(copy.webkitTextStrokeWidth)
                    || copy.paintOrder !== 'stroke') complain(s, pseudo, 'outline', copy.webkitTextStrokeColor);
                if (to - from > .6 || due[1] - due[0] > .6)
                  if (Math.max(Math.abs(from - due[0]), Math.abs(to - due[1])) > .6) complain(s, pseudo, 'cut', from, to, due);
              }
              return words;
            });
            for (const gap of [pct.left - bar.left, bar.right - clock.right]) if (gap < 3 || gap > 9) complain('gap', gap);
            if (clock.left - pct.right < 6) complain('touching');
          }
          return [rows.length, wrong];
        """)
        self.assertEqual([count, wrong], [15, []])

    def test_rows_footer_and_duet_field_have_room(self):
        """Replicata: open the dashboard with a Codex row and a Duet row, and start editing Duet's amount.
        Expectata: a gap between each label and its bar, a line with space on both sides between the rows and the foot of
        the page, and a field wide enough for an amount such as 219.50/500.
        Resultata if red: labels sit on their bars, the foot runs into the last row, or the amount being typed is cut off."""
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 ud.Card("Claude Duet", [ud.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)]
        gap, line, color, background, above, below, text, field = inspect_page(cards, """
          const box = e => e.getBoundingClientRect(), rows = [...document.querySelectorAll('.row')];
          const footer = document.querySelector('footer'), button = document.querySelector('.duet-btn');
          button.disabled = false;
          button.click();
          const input = document.querySelector('.duet-input');
          return [Math.min(...rows.map(r => box(r.querySelector('.row-meter')).top - box(r.querySelector('.row-head')).bottom)),
                  parseFloat(getComputedStyle(footer).borderTopWidth), getComputedStyle(footer).borderTopColor,
                  getComputedStyle(document.body).backgroundColor,
                  box(footer).top - box(rows.at(-1)).bottom, box(footer.firstElementChild).top - box(footer).top,
                  input.scrollWidth, input.clientWidth];
        """)
        self.assertGreaterEqual(gap, 4)
        self.assertGreaterEqual(line, 1)
        self.assertNotIn(color, (background, "rgba(0, 0, 0, 0)"))
        self.assertGreaterEqual(min(above, below), 12)
        self.assertLessEqual(text, field)

    def test_used_up_bar_is_faded(self):
        """Replicata: open the dashboard with Codex at 99% of its week, and again at 100%.
        Expectata: at 100% the bar's color is closer to that of an empty one.
        Resultata if red: a quota that is used up looks like one that still has something left."""
        usable, used_up = (inspect_page([quals.OutputQuals.codex_week("OpenAI Codex", used)], CONTRAST + """
          return contrast(...['.fill', '.clip'].map(s => [getComputedStyle(document.querySelector(s)).backgroundColor]));
        """) for used in (99, 100))
        self.assertLess(used_up, usable)

    def test_forced_colors_and_dark_mode_reach_the_page(self):
        """Replicata: open a page with a failed Duet row in Chrome with a high-contrast theme on, then in dark mode.
        Expectata: with high contrast the failed row's dot is an outline in the color of the text. In dark mode the page is
        dark.
        Resultata if red: the page ignores either setting."""
        page = ud.html_page([ud.Card("Claude Duet", [], NOW, error="missing")], at=NOW).replace("</body>", """<output></output><script>
          const dot = getComputedStyle(document.querySelector('.dot')), body = getComputedStyle(document.body);
          document.querySelector('output').textContent = [dot.boxShadow.includes(body.color), body.backgroundColor].join('|');
        </script></body>""")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "page.html")
            path.write_text(page, encoding="utf-8")
            (_, light), (outlined, _), (_, dark) = (
                re.search("<output>(.*?)</output>", quals.chrome_dom(path.as_uri(), *flags))[1].split("|")
                for flags in ([], ["--force-high-contrast"], ["--blink-settings=preferredColorScheme=0"]))
        self.assertEqual(outlined, "true")
        self.assertNotEqual(light, dark)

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
        """Replicata: two free resets expire at +5s and +8d while a tab stays open across those thresholds.
        Expectata: the pill transitions red -> normal (1 left) -> orange (<=7d) -> red (<=1d) -> grayed
        out at 0 (never hidden), dropping each expired date from its tooltip.
        Resultata if red: stale resets persist, urgency colors don't update live, or zero hides the pill."""
        card = quals.OutputQuals.codex_week("OpenAI Codex", 80)
        first_exp = NOW + dt.timedelta(seconds=5)
        second_exp = NOW + dt.timedelta(days=8)
        card.benefits = ud.Benefits(2, (first_exp, second_exp))
        values = inspect_page([card], r"""
          const pill = document.querySelector('.benefits-badge.reset-credit');
          const read = () => [pill.textContent, pill.hidden,
            ['is-muted', 'is-soon', 'is-urgent'].filter(c => pill.classList.contains(c)),
            pill.dataset.tip.split('\n').length];
          const base = Date.now(), out = [read()];
          for (const dt of [6000, 2 * 86400e3, 7.5 * 86400e3, 8 * 86400e3 + 1000]) {
            Date.now = () => base + dt;
            window.dispatchEvent(new Event('resize'));
            out.push(read());
          }
          return out;
        """)
        self.assertEqual(values, [
            ["↺ 2", False, ["is-urgent"], 3],
            ["↺ 1", False, [], 2],
            ["↺ 1", False, ["is-soon"], 2],
            ["↺ 1", False, ["is-urgent"], 2],
            ["↺ 0", False, ["is-muted"], 1],
        ])

    def test_pill_links_keep_native_anchor_semantics(self):
        """Replicata: inspect Claude's linked reset and extra-usage pills in the browser.
        Expectata: both keep native anchor semantics (no role=button override), show tooltips on focus,
        and don't stick pinned when clicked.
        Resultata if red: tooltip wiring turns links into buttons or leaves tooltips stuck after clicking."""
        card = quals.OutputQuals.claude_card("Claude plan", 10, 16)
        values = inspect_page([card], r"""
          const tip = document.querySelector('[role=tooltip]');
          const pills = [...document.querySelectorAll('.row:first-child a.benefits-badge')];
          const roles = pills.map(p => [p.tagName, p.getAttribute('href'), p.getAttribute('role')]);
          pills[0].focus();
          const onFocus = !tip.hidden;
          pills[0].addEventListener('click', e => e.preventDefault());
          pills[0].click();
          const afterClick = !tip.hidden;
          const blurred = document.activeElement !== pills[0];
          return [roles, onFocus, afterClick, blurred];
        """)
        self.assertEqual(values, [
            [["A", "https://claude.ai/settings/usage", None],
             ["A", "https://claude.ai/settings/usage", None]],
            True, False, True,
        ])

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
        self.assertIn("14.75%", ud.benefits_html(c, NOW))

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
                page = ud.draw_dashboard([card])
            [(label, row)] = quals.OutputQuals.service_rows(page, "Codex METU").items()
            self.assertIn(ud.BAR_META["Codex METU", "168h"][0], label)
            self.assertIn(">12%<", row)

    def test_account_with_credits_and_no_recurring_limit(self):
        """Replicata: Codex returns credits but both recurring windows are null.
        Expectata: its reset pill, $0 pill, and refresh control remain available without a fabricated percent.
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
        self.assertIn('data-count="1"', row)
        self.assertIn(">$0<", row)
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

    def test_refusal_outlasts_five_hours_that_were_not_used_up(self):
        """Replicata: Codex refuses an account whose five hours are 40% used and whose week is 60% used. Leave the page
        open until the five hours are over.
        Expectata: the row is still gray, like a redraw at that moment, because only the next reading can say that Codex
        allows the account again.
        Resultata if red: for up to five minutes a refused account looks usable."""
        windows = [ud.Window("5h", 40, NOW + dt.timedelta(minutes=1), 5 * 3600, burst=True),
                   ud.Window("168h", 60, NOW + dt.timedelta(hours=80), 7 * 86400)]
        card = ud.Card("OpenAI Codex", windows, NOW, allowed=False)
        later = NOW + dt.timedelta(minutes=2)
        gray = inspect_page([card], """
          const gray = () => document.querySelector('.row').classList.contains('waiting');
          const before = gray();
          Date.now = () => """ + str(int(later.timestamp() * 1000)) + """;
          window.dispatchEvent(new Event('resize'));
          return [before, gray()];
        """)
        self.assertEqual(gray, [True, "waiting" in ud.html_page([card], later).split("<main")[1].split('"row-head"')[0]])
        self.assertEqual(gray, [True, True])

    def test_find_claude_skips_nonrelease_extension_folder(self):
        """Replicata: a development extension folder exists alongside a numbered Claude Code installation.
        Expectata: find_claude() selects the numbered executable without crashing.
        Resultata if red: a folder without a version number crashes extension lookup."""
        h = Home()
        with h.env():
            exe = h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-2.3.4/resources/native-binary")
            h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-dev/resources/native-binary")
            self.assertEqual(os.path.realpath(ud.find_claude()), exe)

    def test_failed_refresh_keeps_the_last_reading(self):
        """Replicata: the server read Codex at 35%. Three hours later it reads Codex twice more. First the network is down,
        then it is back and Codex is at 36%.
        Expectata: after the failure the row still has the 35%, the countdown, the graph and the time of that reading, and
        is marked as an error that says what went wrong. After the last reading it has the 36% and no error.
        Resultata if red: one failed request wipes a bar until the next one works, five minutes later."""
        later = NOW + dt.timedelta(hours=3)
        week = lambda used, at: dataclasses.replace(quals.OutputQuals.codex_week("OpenAI Codex", used), as_of=at)
        replies = iter([ud.Card("OpenAI Codex", [], later, error="URLError: no route to host"), week(36, later)])
        seen = []
        with Home().env(), mock.patch.object(ud, "now", return_value=later), \
                mock.patch.object(ud, "readers", return_value={"OpenAI Codex": lambda: next(replies)}):
            handler = golemetry.make_handler([week(35, NOW)], later)
            for _ in range(2):
                quals.OutputQuals.send_bytes(handler, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                [row] = quals.OutputQuals.rows(page).values()
                seen.append([re.search(r">([0-9]+%)<", row)[1], "data-resets-at=" in row, "<figure" in row,
                             int(re.search(r'data-as-of="([0-9]+)"', row)[1]) / 1000, "is-error" in row, "no route" in row])
        self.assertEqual(seen, [["35%", True, True, NOW.timestamp(), True, True],
                                ["36%", True, True, later.timestamp(), False, False]])

    def test_age_of_a_row_that_failed_looks_stale(self):
        """Replicata: Codex was read three hours ago and can't be read now. Copilot could be read.
        Expectata: the three hours under Codex's refresh button have the stale color. Copilot's age doesn't.
        Resultata if red: the age is as gray as if the old percentage were what Codex has just said."""
        old = dataclasses.replace(quals.OutputQuals.codex_week("OpenAI Codex", 35), as_of=NOW - dt.timedelta(hours=3))
        copilot = ud.Card("GitHub Copilot", ud.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)
        colors = inspect_page([ud.merged(old, ud.Card("OpenAI Codex", [], NOW, error="URLError: no route to host")), copilot], """
          const color = (e, name) => getComputedStyle(e)[name];
          document.body.style.color = 'var(--stale)';
          return Object.fromEntries([...document.querySelectorAll('.row')].map(row =>
            [row.querySelector('.name').textContent, color(row.querySelector('.age'), 'color') === color(document.body, 'color')]));
        """)
        self.assertEqual(colors, {"Codex": True, "Copilot": False})

    def codex_after(self, *steps):
        """Codex's row after each of `steps`, which are five minutes apart. A step is a route, and the card that the reader of
        Codex then returns."""
        times = [NOW + i * dt.timedelta(seconds=ud.POLL_S) for i in range(len(steps))]
        read = mock.Mock(side_effect=[dataclasses.replace(card, as_of=at) for at, (_, card) in zip(times, steps)])
        seen = []
        with Home().env(), mock.patch.object(ud, "now", return_value=NOW) as clock, \
                mock.patch.object(ud, "readers", return_value={"OpenAI Codex": read}):
            handler = golemetry.make_handler()
            for clock.return_value, (route, _) in zip(times, steps):
                request = f"POST {route} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n"
                self.assertEqual(quals.OutputQuals.send_bytes(handler, request.encode())[0], 204)
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                seen += quals.OutputQuals.rows(page).values()
        return seen

    # What Codex's reader returns.
    READ = quals.OutputQuals.codex_week("OpenAI Codex", 35)
    DOWN = ud.Card("OpenAI Codex", [], NOW, error="URLError: no route to host")

    def test_failure_that_the_next_poll_may_mend(self):
        """Replicata: a poll reads Codex at 35%. The next one fails. The one after that works and says 36%.
        Expectata: at first nothing about the row changes, except that its refresh icon turns. Then it has the 36%, and the icon
        stands still.
        Resultata if red: a red row and a line of Python for something that mends itself within minutes."""
        before, failed, after = self.codex_after(("/poll", self.READ), ("/poll", self.DOWN),
                                                 ("/poll", quals.OutputQuals.codex_week("OpenAI Codex", 36)))
        self.assertIn(" is-loading", failed)
        self.assertEqual(failed.replace(" is-loading", ""), before)
        self.assertIn(">36%<", after)
        self.assertNotIn(" is-loading", after)

    def test_failure_that_lasts(self):
        """Replicata: a poll reads Codex. The polls of the next 55 minutes fail, then one works, those of the next 70 minutes fail,
        one works, and one fails again.
        Expectata: when the reading is an hour old, the row says what went wrong, until a read works. Any other failure only
        turns the icon.
        Resultata if red: a reader that a change at the provider has broken turns the icon for good, and nobody learns why."""
        rows = self.codex_after(*[("/poll", card) for card in (self.READ, *[self.DOWN] * 11, self.READ, *[self.DOWN] * 14,
                                                              self.READ, self.DOWN)])
        said = [("is-error" in row, "no route" in row, " is-loading" in row) for row in rows]
        fine, turns, tells = (False, False, False), (False, False, True), (True, True, False)
        self.assertEqual(said, [fine, *[turns] * 11, fine, *[turns] * 11, *[tells] * 3, fine, turns])

    def test_click_that_fails(self):
        """Replicata: a poll reads Codex, and the next one fails. Click the icon that turns. That fails too, and so does the next
        poll. The one after that works.
        Expectata: the row says what went wrong, from the click until a read works.
        Resultata if red: the icon goes on turning as if nobody had clicked, and the reason is a secret for an hour."""
        rows = self.codex_after(("/poll", self.READ), ("/poll", self.DOWN), (ud.refresh_path("OpenAI Codex"), self.DOWN),
                                ("/poll", self.DOWN), ("/poll", self.READ))
        self.assertEqual(["no route" in row for row in rows], [False, False, True, True, False])
        self.assertEqual([" is-loading" in row for row in rows], [False, True, False, False, False])

    def test_login_that_runs_out_between_polls(self):
        """Replicata: a poll reads Codex. At the next one its login has run out.
        Expectata: the row has the command that signs in again.
        Resultata if red: the icon turns for an hour, though only a new login helps."""
        out = dataclasses.replace(self.DOWN, sign_in="codex login")
        self.assertEqual(["<code>codex login</code>" in row and "is-error" in row and " is-loading" not in row
                          for row in self.codex_after(("/poll", self.READ), ("/poll", out))], [False, True])

    def test_row_that_waits_for_the_next_poll(self):
        """Replicata: two accounts could be read five and twenty minutes ago, but not now. A third one could.
        Expectata: the icons of the first two turn. Only the twenty minutes have the stale color.
        Resultata if red: the page looks as if nothing were wrong with an old percentage, or as if something were with a new one."""
        def waits(service, minutes):
            read = dataclasses.replace(quals.OutputQuals.codex_week(service, 35), as_of=NOW - dt.timedelta(minutes=minutes))
            return ud.merged(ud.merged(read, read), dataclasses.replace(self.DOWN, service=service), patient=True)
        looks = inspect_page([waits("OpenAI Codex", 5), waits("Codex METU", 20),
                              ud.Card("GitHub Copilot", ud.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)], """
          const style = e => getComputedStyle(e);
          document.body.style.color = 'var(--stale)';
          return Object.fromEntries([...document.querySelectorAll('.row')].map(row => [row.querySelector('.name').textContent, [
            style(row.querySelector('.refresh-btn svg')).animationName !== 'none',
            style(row.querySelector('.age')).color === style(document.body).color]]));
        """)
        self.assertEqual(looks, {"Codex": [True, False], "METU Codex": [True, True], "Copilot": [False, False]})

    def test_drawn_page_shows_what_was_recorded(self):
        """Replicata: Claude's week is 9% used, with Fable at 16%, and an Antigravity week ends in a day. Draw the
        dashboard then, and a day and an hour after that reset, when a new Antigravity week is running, and an hour
        after that one ends, when nobody has started another and Antigravity gives no reset time.
        Expectata: the non-Fable graph shows the 2% on its bar, and Antigravity's row counts from the later reset.
        Resultata if red: the graph shows the whole week's 9%, or the row loses its countdown or counts from an
        older reset."""
        hour = dt.timedelta(hours=1)
        first, second = NOW + 24 * hour, NOW + 192 * hour
        with Home().env(), mock.patch.object(ud, "now") as clock:
            for at, used, reset in ((NOW, 30, first), (first + 25 * hour, 30, second), (second + hour, 0, None)):
                clock.return_value = at
                page = ud.draw_dashboard([quals.OutputQuals.claude_card("Claude plan", 9, 16), ud.Card("Antigravity", [
                    ud.Window("Gemini Models weekly", used, reset, duration_s=604800, group="Gemini Models")], at)])
        rows = quals.OutputQuals.rows(page)
        shown = json.loads(html.unescape(re.search(r'data-values="([^"]*)"', rows[quals.NON_FABLE])[1]))
        self.assertEqual([pct for _, pct in shown], ["2.0%"])
        self.assertIn(f'data-resets-at="{int(second.timestamp() * 1000)}"', rows["Gemini"])

    def test_unused_half_counts_from_the_same_moment(self):
        """Replicata: use both halves of a Claude week until its reset. In the next week use everything but Fable, or only
        Fable, for three days. Then Claude starts the week over early, and nobody starts the next one.
        Expectata: both of the account's bars count from the first reading of the new week.
        Resultata if red: the bar that wasn't used counts from the reset of three days before, and sorts to the top."""
        hour = dt.timedelta(hours=1)
        for first, later in (0, 0), (10, 40):
            with self.subTest(fable=later), Home().env(), mock.patch.object(ud, "now") as clock:
                for hours, used, fable, reset in ((0, 30, 20, 84), (90, 5, first, 252), (160, 20, later, 252),
                                                  (162, 0, 0, None), (170, 0, 0, None)):
                    clock.return_value = NOW + hours * hour
                    card = quals.OutputQuals.claude_card("Claude plan", used, fable)
                    page = ud.draw_dashboard([dataclasses.replace(card, as_of=clock.return_value, windows=[
                        dataclasses.replace(w, resets_at=reset and NOW + reset * hour) for w in card.windows])])
                ends = [int(ms) for ms in re.findall(r'class="reset"[^>]*><time data-resets-at="(\d+)"', page)]
                self.assertEqual([(ms / 1000 - NOW.timestamp()) / 3600 for ms in ends], [162, 162])

    def test_reset_that_wobbles_stays_put(self):
        """Replicata: Codex gives the resets of its week and of its five hours one second later at the next reading, and two
        seconds earlier at the one after, as it did from Dec 17 to 21. After that the five hours are over, and it gives
        the reset of the next five.
        Expectata: both countdowns run to the same moments until then. Then the five-hour one runs to the new reset.
        Resultata if red: an alarm belongs to a moment, so the bell on a countdown goes out at the next poll, five
        minutes after it was set."""
        hour = dt.timedelta(hours=1)

        def reading(seconds, burst=2):
            by = dt.timedelta(seconds=seconds)
            return ud.Card("OpenAI Codex", [ud.Window("5h", 30, NOW + burst * hour + by, 5 * 3600, burst=True),
                                            ud.Window("168h", 35, NOW + 80 * hour + by, 7 * 86400)], NOW)

        replies, seen = iter([reading(1), reading(-2), reading(0, burst=7)]), []
        with Home().env(), mock.patch.object(ud, "now", return_value=NOW), \
                mock.patch.object(ud, "readers", return_value={"OpenAI Codex": lambda: next(replies)}):
            handler = golemetry.make_handler([reading(0)], NOW)
            for _ in range(3):
                quals.OutputQuals.send_bytes(handler, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                seen.append([(ud.epoch(int(ms) / 1000) - NOW) / hour for ms in re.findall(r'data-resets-at="([0-9]+)"', page)])
        self.assertEqual(seen, [[2, 80], [2, 80], [7, 80]])

    def test_readings_outlive_a_save_that_changes_their_fields(self):
        """Replicata: the server is running and has read Codex. Save a source whose cards, windows, benefits and token counts
        have one field that those of the reading lack, and lack one that those have. Refresh Duet. Then refresh Codex, whose
        reading was still under way during the save.
        Expectata: the server redraws the page from the reading, both times.
        Resultata if red: the running dashboard turns down the new source until somebody restarts it."""
        def before(x, **changes):
            """`x` as the source before the save made it: without today's last field, and with one that is gone today."""
            names = [f.name for f in dataclasses.fields(x)][:-1]
            old = {name: getattr(x, name) for name in names} | changes
            return dataclasses.make_dataclass(type(x).__name__, [*names, "gone"])(**old, gone=None)

        def codex(used):
            card = quals.OutputQuals.codex_week("OpenAI Codex", used)
            return before(card, windows=[before(w) for w in card.windows], benefits=before(card.benefits), tokens=before(card.tokens))
        with Home().env(), mock.patch.object(ud, "now", return_value=NOW), \
                mock.patch.object(ud, "readers", return_value={"Claude Duet": ud.duet_card, "OpenAI Codex": lambda: codex(36)}):
            handler = golemetry.make_handler([codex(35)], NOW)
            shown = []
            for service in ("Claude Duet", "OpenAI Codex"):
                code = quals.OutputQuals.send_bytes(handler, f"POST {ud.refresh_path(service)} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())[0]
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                shown.append((code, re.search(r">(\d+%)<", quals.OutputQuals.rows(page)["Codex"])[1]))
        self.assertEqual(shown, [(204, "35%"), (204, "36%")])

    def test_mixed_refresh_outcomes(self):
        """Replicata: two simultaneous refreshes succeed for just one account.
        Expectata: reload to show the successful update, retaining the other account's error.
        Resultata if red: either the new numbers or the error disappears."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in ud.CODEX_LOGINS]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          if (!history.state?.started) {
            history.replaceState({started:true}, "");
            const [fail, ok] = document.querySelectorAll("[data-refresh]");
            window.fetch = async path => new Response(null, {status: path === ok.dataset.refresh ? 204 : 500});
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

    def test_request_without_an_answer_has_failed(self):
        """Replicata: stop the dashboard's program. In the tab that is still open, click a refresh button and a switch.
        Expectata: both can be clicked again, both show that they failed, and the switch says why.
        Resultata if red: they pulse for good."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in ud.CODEX_LOGINS]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          window.fetch = async () => { throw new TypeError("no server"); };
          const buttons = [document.querySelector("[data-refresh]"), document.querySelector("[data-switch]")];
          buttons.forEach(button => button.click());
          setTimeout(() => document.body.dataset.seen = JSON.stringify([
            buttons.map(button => button.disabled || button.classList.contains("is-loading")),
            buttons[0].closest(".is-refresh-error") !== null, buttons[1].classList.contains("is-switch-error"),
            buttons[1].dataset.tip.includes("no server")]), 100);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])),
                         [[False, False], True, True, True])

    def test_saved_change_reaches_an_idle_tab(self):
        """Replicata: save golemguts.py while a tab is open. Do it again while the Duet entry is open in the tab, and with a
        server that answers the tab's question with an error.
        Expectata: the first tab reloads within seconds, once. The other two stay as they are.
        Resultata if red: a change needs a reload by hand, or takes away what is being typed, or the tab reloads forever."""
        for entry, status, loads in ((False, 200, 2), (True, 200, 1), (False, 500, 1)):
            with self.subTest(entry=entry, status=status):
                page = ud.html_page([ud.Card("Claude Duet", [], NOW, error="x")], at=NOW).replace("</script>", f"""
                  const loads = 1 + (history.state?.loads ?? 0);
                  history.replaceState({{...history.state, loads}}, "");
                  document.body.dataset.loads = loads;
                  window.fetch = async () => new Response(loads === 1 ? "newer" : "{ud.edition()}", {{status: {status}}});
                  if ({json.dumps(entry)}) document.querySelector(".duet-btn").click();
                </script>""")
                _, dom = quals.browser_session(page, NOW, 7)
                self.assertIn(f'data-loads="{loads}"', dom)

    def test_duet_error_survives_parallel_refresh(self):
        """Replicata: submit an incomplete Duet amount and simultaneously refresh Codex.
        Expectata: the incorrect value remains available for correction.
        Resultata if red: the successful response reloads away the input."""
        cards = [quals.OutputQuals.codex_week("Codex METU", 20), ud.Card("Claude Duet", [], NOW, error="x")]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          if (!history.state?.started) {
            history.replaceState({started:true}, "");
            window.fetch = async path => new Response(null, {status: path === "/duet" ? 500 : 204});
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

    def test_second_enter_sends_nothing(self):
        """Replicata: click the Duet percentage and press Enter twice, quickly.
        Expectata: one request. Resultata if red: the amount is sent twice."""
        page = ud.html_page([ud.Card("Claude Duet", [], NOW, error="x")], at=NOW).replace("</script>", """
          document.querySelector(".duet-btn").click();
          for (const _ of "12")
            document.querySelector("input").dispatchEvent(new KeyboardEvent("keydown", {key:"Enter"}));
        </script>""")
        posts, _ = quals.browser_session(page, NOW, 1)
        self.assertEqual(posts.count("/duet"), 1)

    def test_escape_gives_the_focus_back(self):
        """Replicata: open the Duet entry with Enter and press Escape.
        Expectata: the entry is gone and the percentage has the focus again.
        Resultata if red: the focus is nowhere, so Enter doesn't open the entry again."""
        card = ud.Card("Claude Duet", [ud.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)
        entries, focused = inspect_page([card], """
          const button = document.querySelector('.duet-btn');
          button.disabled = false;
          button.click();
          document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}));
          return [document.querySelectorAll('.duet-input').length, document.activeElement === button];
        """)
        self.assertEqual((entries, focused), (0, True))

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

    def test_reset_crosses_zero_live_to_idle_and_active_row_fits(self):
        """Replicata: render an active Codex row resetting in +1s, advance the browser clock past zero by 2s
        via tick(), and check tooltip and layout fit.
        Expectata: text flips from '1s till reset' to '−1s idle', tooltip updates live from reset date to
        reset date + idle_tip, and the active row highlight causes no horizontal overflow. The countdown's name for
        screen readers is what it shows.
        Resultata if red: elapsed timer stays 'till reset', tooltip goes stale, or highlight overflows."""
        reset = NOW + dt.timedelta(seconds=1)
        card = ud.Card("OpenAI Codex", [ud.Window("168h", 20, reset, duration_s=7 * 86400)], NOW)
        page = ud.html_page([card], at=NOW, active={"OpenAI Codex"})
        dom = quals.browser_dom(page, NOW, r"""<output></output><script>
          const row = document.querySelector('.row.is-active');
          const box = row.querySelector('.reset');
          const tip = document.querySelector('[role=tooltip]');
          const before = [box.textContent.trim(), box.dataset.tip,
                          document.documentElement.scrollWidth <= window.innerWidth];
          Date.now = () => Number(box.querySelector('time').dataset.resetsAt) + 1000;
          window.dispatchEvent(new Event('resize'));
          box.focus();
          const after = [box.textContent.trim(), box.dataset.tip, tip.textContent, box.ariaLabel || box.textContent.trim()];
          document.querySelector('output').textContent = JSON.stringify({before, after});
        </script>""")
        actual = json.loads(re.search(r"<output>(.*?)</output>", dom)[1])
        want_before = f'1s {ud.L["reset_suffix"]}'.strip()
        want_after = f'−1s {ud.L["idle_suffix"]}'.strip()
        self.assertEqual(actual["before"], [want_before, quals.reset_tooltip(reset, "reset_tip"), True])
        want_tip = quals.reset_tooltip(reset, "idle_tip")
        self.assertEqual(actual["after"], [want_after, want_tip, want_tip, want_after])


class ControlQuals(unittest.TestCase):
    def test_long_account_name_fits_a_narrow_pane(self):
        """Replicata: leave out `short` for an account that its provider names after a long email address. Open the page
        in a pane 320 pixels wide, with some of that account's quota wasted, set an alarm on it, and wait until it goes off.
        Expectata: the name goes on several lines wherever it is too long for one.
        Resultata if red: the page is wider than the pane, or the notice is cut off."""
        settings = json.loads(json.dumps(quals.ACCOUNTS))
        del settings["claude"]["Claude plan"]["short"]
        ud.configure_accounts(**settings, prefer_fable=False)
        self.addCleanup(ud.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        name = "firstname.lastname@university.example.edu's Organization"
        card = dataclasses.replace(quals.OutputQuals.claude_card("Claude plan", 10, 16), account_name=name)
        page = ud.html_page([card], at=NOW, waste={"Claude plan": {"seven_day": {int(NOW.timestamp() // 86400): 20.0}}})
        texts, page_fits, notice_fits = inspect_window(page, """
          at(320, 800);
          doc.querySelector('.reset').click();
          at(320, 800, 10 * 86400);
          const root = doc.documentElement, notice = doc.querySelector('.alarms button'), box = notice.getBoundingClientRect();
          return [['.name', '.waste li', '.alarms button'].map(s => doc.querySelector(s).textContent),
                  root.scrollWidth <= root.clientWidth, box.left >= 0 && box.right <= root.clientWidth && notice.scrollWidth <= notice.clientWidth];
        """)
        for text in texts:
            self.assertIn(name, text)
        self.assertEqual((page_fits, notice_fits), (True, True))

    @staticmethod
    def cards():
        return [ud.Card("Antigravity", ud.parse_antigravity(AGY_FIXTURE)[0], NOW),
                ud.Card("OpenAI Codex", ud.parse_codex(quals.CODEX_FIXTURE)[0], NOW)]

    def test_clock_columns(self):
        """Replicata: show usable quotas with different reset times and different name lengths.
        Expectata: both clocks are visible and right aligned in columns, the main one on the bar. Usable bars
        stay usable.
        Resultata if red: one timer is missing, drifts, or incorrectly grays out its bar."""
        positions = inspect_page(self.cards(), """
          return Array.from(document.querySelectorAll('.row'), r => {
            const pos = s => r.querySelector(s)?.getBoundingClientRect().right;
            return [pos('.burst time'),pos('.row-meter .reset time'),r.classList.contains('waiting')];
          });
        """)
        for short, long, waiting in positions:
            self.assertTrue(short and long)
            self.assertFalse(waiting)
        self.assertEqual(len(set(map(tuple, positions))), 1)

    def test_arm_cancel_ring(self):
        """Replicata: arm two alarms, cancel one, then skip past both deadlines and dismiss.
        Expectata: each bell toggles independently and only the armed service rings once.
        Resultata if red: a sleeping tab misses an alarm, repeats it or rings a canceled one."""
        values = inspect_page(self.cards(), """
          const [a,b] = document.querySelectorAll('.row');
          const x = a.querySelector('.burst'), y = b.querySelector('.reset');
          const states = () => [x,y].map(el=>el.ariaPressed);
          x.click(); y.click();
          const armed = states();
          y.click();
          const next = states();
          const label = a.querySelector('.name').textContent, title = document.title;
          Date.now = () => 2e12;
          const tick = () => window.dispatchEvent(new Event('resize'));
          tick();
          const notice = document.querySelector('[role=alert]');
          const result = [armed,next,notice?.innerText.trim() === label,document.title.includes(label)];
          notice?.querySelector('button')?.click();
          x.click();
          tick();
          return [...result, !notice?.innerText.trim(), document.title === title, states()];
        """)
        self.assertEqual(values, [["true", "true"], ["true", "false"], True, True, True, True, ["false", "false"]])

    def test_alarm_outlasts_a_missing_percentage(self):
        """Replicata: Antigravity gives the end of its five hours, but no percentage. Set an alarm for that moment. The next
        reading has the percentage, too.
        Expectata: the bell is still on the ring.
        Resultata if red: the bell is gone, but the alarm goes off, and no click can cancel it."""
        def page(pct, state):
            short = ud.Window("Gemini Models 5h", pct, NOW + dt.timedelta(hours=3), 5 * 3600, burst=True, group="Gemini Models")
            week = ud.Window("Gemini Models weekly", 20, NOW + dt.timedelta(hours=60), 7 * 86400, group="Gemini Models")
            return ud.html_page([ud.Card("Antigravity", [short, week], NOW)], at=NOW).replace(
                "<script>", f"<script>history.replaceState({state}, '');")
        read = "<output></output><script>const ring = document.querySelector('.burst'); %s; " \
               "document.querySelector('output').textContent = JSON.stringify([ring.ariaPressed, history.state]);</script>"
        shown = lambda dom: json.loads(html.unescape(re.search(r"<output>(.*?)</output>", dom)[1]))
        first, state = shown(browser_dom(page(None, "null"), NOW, read % "ring.click()"))
        then, _ = shown(browser_dom(page(30, json.dumps(state)), NOW, read % ""))
        self.assertEqual((first, then), ("true", "true"))

    def test_alarm_from_the_keyboard(self):
        """Replicata: Tab to a countdown. Press Enter, then the space bar, then another key.
        Expectata: Enter sets the alarm, and the space bar clears it without scrolling the page. The other key does nothing.
        Resultata if red: alarms need a mouse or a finger."""
        values = inspect_page(self.cards(), """
          const clock = document.querySelector('.reset');
          return ['Enter', ' ', 'a'].map(key => {
            const press = new KeyboardEvent('keydown', {key, bubbles: true, cancelable: true});
            clock.dispatchEvent(press);
            return [clock.ariaPressed, press.defaultPrevented];
          });
        """)
        self.assertEqual(values, [["true", True], ["false", True], ["false", False]])

    def test_tap_on_a_countdown_shows_its_date(self):
        """Replicata: on a touch screen, tap a countdown, then tap it again.
        Expectata: the first tap shows when it ends and sets its alarm. The second undoes both.
        Resultata if red: a phone has no way to read the date of a reset (so since the alarms came, Dec 19)."""
        values = inspect_page(self.cards(), """
          const tip = document.getElementById('tip');
          return ['.burst', '.reset'].map(s => {
            const clock = document.querySelector(s);
            return [1, 2].map(() => {
              for (const type of ['pointerenter', 'pointerdown', 'pointerup', 'pointerleave'])
                clock.dispatchEvent(new PointerEvent(type, {pointerType: 'touch', bubbles: !/enter|leave/.test(type)}));
              clock.click();
              return [tip.hidden, tip.textContent === clock.dataset.tip, clock.ariaPressed];
            });
          });
        """)
        for first, second in values:
            self.assertEqual(first, [False, True, "true"])
            self.assertEqual([second[0], second[2]], [True, "false"])

    def test_finished_drag_leaves_nothing_behind(self):
        """Replicata: drag a row by its name onto the next row and let go. Click a name with a hand that shakes by one
        pixel. Click it again. (Firefox sends a click at the end of a drag, too. Chrome doesn't.)
        Expectata: no tooltip after the drag. The first click shows the name's tooltip and the second hides it. The name
        that is dragged gets the pointer's movements wherever the pointer goes.
        Resultata if red: after every drag a tooltip covers part of a neighboring row until the next click, or
        clicks on a name do nothing, or a row stops following the pointer once that has left its name."""
        page = ud.html_page(self.cards(), at=NOW).replace("</body>", """<output></output><script type="module">
          const tip = document.getElementById('tip'), rows = () => [...document.querySelectorAll('.row')], seen = [];
          let held = [];
          Element.prototype.setPointerCapture = function(id) { held.push([this, id]); };
          async function press(path) {
            const grip = rows()[0].querySelector('.name'), top = grip.getBoundingClientRect().top;
            const point = (type, clientY) => grip.dispatchEvent(new PointerEvent(type, {bubbles: true, pointerId: 7, clientY}));
            held = [];
            point('pointerdown', top);
            grip.focus();
            for (const y of path(top)) point('pointermove', y);
            point('pointerup', top);
            grip.click();
            await new Promise(done => setTimeout(done));
            seen.push([tip.hidden, held.length === 1 && held[0][0] === grip && held[0][1] === 7]);
          }
          await press(() => [rows()[1].getBoundingClientRect().bottom - 1]);
          await press(top => [top + 1]);
          await press(() => []);
          document.querySelector('output').textContent = JSON.stringify(seen);
        </script></body>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(json.loads(re.search("<output>(.*?)</output>", dom)[1]), [[True, True], [False, True], [True, True]])

    def test_reload_during_a_drag_waits_for_its_end(self):
        """Replicata: grab the first of two rows. While it is held, a refresh finishes, or, on the public page, the five
        minutes until the next reload are over. Then drop it below the other one.
        Expectata: the page reloads after the drop, with the rows in their new order.
        Resultata if red: the reload ends the drag, and the row is back where it was."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in ud.CODEX_LOGINS]
        for options in {}, dict(public_url="https://example.org/"):
            with mock.patch.object(ud, "POLL_S", 1):  # instead of five minutes
                page = ud.html_page(cards, at=NOW, **options)
            page = page.replace("</script>", """
              const names = () => [...document.querySelectorAll(".name")].map(name => name.textContent);
              if (!history.state?.first) {
                history.replaceState({...history.state, first: names()}, "");
                window.fetch = async () => new Response(null, {status: 204});
                Element.prototype.setPointerCapture = () => {};
                const rows = document.querySelectorAll(".row"), grip = rows[0].querySelector(".name");
                const point = (type, row) => grip.dispatchEvent(new PointerEvent(type, {clientY: row.getBoundingClientRect().bottom - 1}));
                point("pointerdown", rows[0]);
                point("pointermove", rows[1]);
                document.querySelector("[data-refresh]")?.click();
                setTimeout(() => { point("pointerup", rows[1]); point("lostpointercapture", rows[1]); }, 1500);
              } else {
                document.body.dataset.orders = JSON.stringify([history.state.first, names()]);
                for (let id = setTimeout(() => {}); id > 0; id--) clearTimeout(id);  // One reload is enough.
              }
            </script>""")
            _, dom = quals.browser_session(page, NOW, 2)
            with self.subTest(options):
                self.assertIn("data-orders", dom)
                first, now = json.loads(html.unescape(re.search(r'<body [^>]*data-orders="([^"]*)"', dom)[1]))
                self.assertEqual((len(first), now), (2, first[::-1]))

    def test_tick_during_a_press_leaves_the_click_alone(self):
        """Replicata: press on a countdown and let go after the next second has begun.
        Expectata: what was pressed is still on the page at the release. (A browser drops the click otherwise.)
        Resultata if red: about one click in ten sets no alarm."""
        gone = inspect_page(self.cards(), """
          const clocks = [...document.querySelectorAll('.reset, .burst')], read = () => clocks.map(c => c.textContent);
          const before = read(), watch = new MutationObserver(() => {});
          clocks.forEach(c => watch.observe(c, {childList: true}));
          Date.now = (now => () => now + 1000)(Date.now());
          window.dispatchEvent(new Event('resize'));
          return [read().every((text, i) => text !== before[i]), watch.takeRecords().flatMap(r => [...r.removedNodes]).map(n => n.nodeName)];
        """)
        self.assertEqual(gone, [True, []])

    def test_tick_help(self):
        """Replicata: focus the reading tick and the wall clock tick on a stale reading.
        Expectata: each describes the corresponding share of elapsed time.
        Resultata if red: an unlabeled or stale tick makes usage and target indistinguishable."""
        c = quals.OutputQuals.codex_week("OpenAI Codex", 10)
        c.as_of = NOW - dt.timedelta(hours=42)
        c.windows[0].resets_at = NOW + dt.timedelta(hours=84)
        values = inspect_page([c], """
          return ['.now','.ghost'].map(s=>{
            document.querySelector(s).focus();
            return document.getElementById('tip').innerText;
          });
        """)
        for n, tip in zip([25, 50], values, strict=True):
            self.assertRegex(tip, rf"{n}(\.0+)?%")

    def test_row_moves_up_to_the_end_and_with_the_keys(self):
        """Replicata: drag the last of three rows above the first one, and then to below the list. Try the first of these with
        the right button, and with no button. Then, with its name focused, press ↑ three times, Enter once and ↓ once.
        Expectata: the row goes where it was dropped, and nowhere without the main button. Each arrow key moves it by one row, as far
        as there is one, and its name keeps the focus.
        Resultata if red: rows only move down, or only with a mouse, or by accident."""
        places, focused = inspect_page(self.cards(), """
          const rows = () => [...document.querySelectorAll('.row')], mine = rows()[2], grip = mine.querySelector('.name'), places = [];
          Element.prototype.setPointerCapture = () => {};
          function drag(clientY, button, types = ['pointerdown', 'pointermove', 'pointerup']) {
            for (const type of types) grip.dispatchEvent(new PointerEvent(type, {clientY, button}));
            places.push(rows().indexOf(mine));
          }
          const top = () => rows()[0].getBoundingClientRect().top + 1;
          drag(top(), 0);
          drag(innerHeight + 5000, 0);
          drag(top(), 2);
          drag(top(), 0, ['pointermove', 'pointerup']);
          for (const key of ['ArrowUp', 'ArrowUp', 'ArrowUp', 'Enter', 'ArrowDown']) {
            grip.dispatchEvent(new KeyboardEvent('keydown', {key}));
            places.push(rows().indexOf(mine));
          }
          return [places, document.activeElement === grip];
        """)
        self.assertEqual(places, [0, 2, 2, 2, 1, 0, 0, 0, 1])
        self.assertTrue(focused)

    def test_row_without_a_place_in_the_chosen_order_comes_last(self):
        """Replicata: sort by the countdown of the five-hour limits. One row has no such limit. Then drag the rows into another
        order, and add an account in the settings.
        Expectata: the row without that countdown comes last, and so does the new account's row.
        Resultata if red: they are in the middle, or in front."""
        cards = [quals.OutputQuals.codex_week("Codex METU", 35), *self.cards()]
        page = ud.html_page(cards, at=NOW).replace("</script>", """
          const key = row => row.querySelector(".trend").dataset.trend, rows = () => [...document.querySelectorAll(".row")];
          if (!history.state.orders) {
            document.querySelector("[data-sort=burst]").click();
            const bare = rows().filter(row => !row.querySelector(".burst time")).map(key);
            const [first, ...others] = rows().map(key), order = others.reverse();  // As dragged before `first` was there.
            history.replaceState({...history.state, order, orders: [bare, rows().map(key), [...order, first]]}, "");
            location.reload();
          } else {
            document.body.dataset.orders = JSON.stringify([...history.state.orders, rows().map(key)]);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        bare, by_burst, expected, actual = json.loads(html.unescape(re.search(r'<body [^>]*data-orders="([^"]*)"', dom)[1]))
        self.assertEqual((len(by_burst), by_burst[-1:]), (4, bare))
        self.assertEqual(actual, expected)

    def test_reorder(self):
        """Replicata: sort by name, drag the top row below its neighbor, then use both time headers.
        Expectata: the graph travels with its row, clocks sort chronologically, urgency restores server order.
        Resultata if red: the order sticks, a disclosure changes owners or one header is inert."""
        actual = inspect_page(self.cards(), """
          const rows = () => [...document.querySelectorAll('.row')];
          const initial = rows(), indices = () => rows().map(r=>initial.indexOf(r));
          const sort = key => document.querySelector('[data-sort="'+key+'"]')?.click();
          sort("name");
          const first = rows()[0], names = rows().map(r=>r.querySelector('.name').textContent);
          first.querySelector('summary').click();
          const grip = first.querySelector('.grip');
          for (const [type,r] of [['pointerdown',first],['pointermove',rows()[1]],['pointerup',rows()[1]]])
            grip?.dispatchEvent(new PointerEvent(type,{clientY:r.getBoundingClientRect().bottom-1,bubbles:true}));
          const moved = rows()[1] === first && first.querySelector('details').open;
          const sorted = ['reset','burst'].map(key => {
            sort(key);
            const stamps = rows().map(r=> Number(r.querySelector('.'+key+' time')?.dataset.resetsAt));
            return stamps.every((x,i) => i===0 || x>=stamps[i-1]);
          });
          sort("urgency");
          return [names,moved,sorted,indices()];
        """)
        self.assertEqual(actual, [["Antigravity Opus/GPT", "Codex", "Gemini"], True, [True, True], [0, 1, 2]])


class PreferenceQuals(unittest.TestCase):
    """The settings say whether Fable is worth saving quota for: prefer_fable."""

    @staticmethod
    @contextlib.contextmanager
    def prefer_fable(preference):
        ud.configure_accounts(**quals.ACCOUNTS, prefer_fable=preference)
        try:
            yield
        finally:
            ud.configure_accounts(**quals.ACCOUNTS, prefer_fable=True)

    def test_no_separate_fable_bar_unless_fable_is_preferred(self):
        """Replicata: set prefer_fable to false. METU's week is 75.2% used, with Fable at 40% of its half, and
        the other Claude login can't be read.
        Expectata: one bar per Claude account, named for the account alone. METU's is at 75.2%, with no bracket.
        Resultata if red: the page still steers by a Fable quota that nobody is saving."""
        metu = quals.OutputQuals.claude_card("Claude METU", 75.2, 40)
        with self.prefer_fable(False):
            rows = quals.OutputQuals.rows(ud.html_page([metu, ud.Card("Claude plan", [], NOW, error="HTTP 401")], at=NOW))
        self.assertEqual(set(rows), {"METU", "Claude"})
        self.assertIn(">75.2%<", rows["METU"])
        self.assertNotIn("is-exhausted", rows["METU"])
        self.assertNotIn("fable-limit", "".join(rows.values()))

    def test_graphs_outlive_a_change_of_preference(self):
        """Replicata: take three readings with prefer_fable false, change it to true, and change it back.
        Expectata: every bar's graph has all three readings each time.
        Resultata if red: a graph starts over, or has a gap for as long as the other view was on show."""
        def points(page):
            return {label: len(json.loads(html.unescape(re.search(r'data-values="([^"]+)"', row)[1])))
                    for label, row in quals.OutputQuals.rows(page).items()}
        with Home().env():
            for minutes, total, fable in [(0, 10, 16), (5, 11, 18), (10, 12, 18)]:
                card = quals.OutputQuals.claude_card("Claude METU", total, fable)
                card.as_of += dt.timedelta(minutes=minutes)
                with self.prefer_fable(False):
                    pooled = points(ud.draw_dashboard([card]))
            with self.prefer_fable(True):
                split = points(ud.draw_dashboard([card]))
            with self.prefer_fable(False):
                self.assertEqual(points(ud.draw_dashboard([card])), pooled)
        self.assertEqual(pooled, {"METU": 3})
        self.assertEqual(split, {"METU Fable": 3, "METU non-Fable": 3})


class WasteQuals(unittest.TestCase):
    """The foot of the page shows how much quota has gone to waste. 100% is one whole bar."""
    HOUR = dt.timedelta(hours=1)
    WEEK = 168 * HOUR

    def foot(self, *steps, prefer_fable=False):
        """The total and each account's part of it on the page, after one reading for each of `steps`: the hours since
        NOW, and the cards read then."""
        ud.configure_accounts(**quals.ACCOUNTS, prefer_fable=prefer_fable)
        self.addCleanup(ud.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        with Home().env(), mock.patch.object(ud, "now") as clock:
            for hours, cards in steps:
                clock.return_value = NOW + hours * self.HOUR
                self.page = ud.draw_dashboard([dataclasses.replace(card, as_of=clock.return_value) for card in cards])
        self.assertIn('<section class="trend waste"', self.page)
        foot = self.page.split('<section class="trend waste"')[1].split("</section>")[0]
        text = lambda markup: html.unescape(re.sub("<[^>]+>", "", markup)).strip()
        parts = [text(item).rsplit(" ", 1) for item in re.findall(r"<li.*?</li>", foot, re.S)]
        return text(re.search(r'class="waste-total".*?</div>', "<div " + foot, re.S)[0].split(">", 1)[1]), dict(parts)

    @classmethod
    def codex(cls, used, reset):
        """The personal Codex account at `used` percent of a week that ends `reset` hours after NOW, or that hasn't started."""
        ends = None if reset is None else NOW + reset * cls.HOUR
        return ud.Card("OpenAI Codex", [ud.Window("168h", used, ends, 7 * 86400)], NOW)

    def test_what_is_left_at_a_reset_is_wasted(self):
        """Replicata: Codex's week ends at 70%, the next one at 100%, and the one after that at 95%.
        Expectata: 35% of a bar went to waste. Redrawing the page doesn't change that.
        Resultata if red: the graph shows something else than what the bars had left when they started over."""
        weeks = [(1, [self.codex(70, 2)]), (3, [self.codex(0, 170)]), (169, [self.codex(100, 170)]),
                 (171, [self.codex(4, 338)]), (337, [self.codex(95, 338)]), (339, [self.codex(0, 506)])]
        self.assertEqual(self.foot(*weeks, weeks[-1], weeks[-1]), ("35.0%", {"Codex": "35.0%"}))

    def test_reading_without_its_reset_wastes_nothing(self):
        """Replicata: Codex has used 20% five days into its week. One reply lacks the reset time, the next one has it again.
        The week ends at 20%.
        Expectata: 80% of a bar went to waste, all of it when the week ended.
        Resultata if red: a gap in one reply counts as days of quota lost, for good."""
        steps = [(120, [self.codex(20, 168)]), (121, [self.codex(20, None)]), (122, [self.codex(20, 168)]), (169, [self.codex(0, 336)])]
        self.assertEqual([self.foot(*steps[:n])[0] for n in (3, 4)], ["0.0%", "80.0%"])

    def test_quota_that_nobody_starts_is_wasted(self):
        """Replicata: Codex's week ends at 100%. Nobody uses Codex for the next 42 hours, so its next week doesn't
        start. Then somebody does. Later the same happens again, and that time the week still hasn't started.
        Expectata: a quarter of a bar went to waste the first time. The second time it grows by the hour.
        Resultata if red: the most complete waste of all isn't counted."""
        used_up = [(1, [self.codex(100, 2)]), (3, [self.codex(0, None)]), (43.9, [self.codex(0, None)]), (44, [self.codex(1, 212)])]
        self.assertEqual(self.foot(*used_up), ("25.0%", {"Codex": "25.0%"}))
        again = [*used_up, (211, [self.codex(100, 212)]), (213, [self.codex(0, None)]), (212 + 84, [self.codex(0, None)])]
        self.assertEqual(self.foot(*again), ("75.0%", {"Codex": "75.0%"}))

    def test_early_reset_wastes_no_more_than_the_time_that_passed(self):
        """Replicata: OpenAI resets everybody's Codex halfway through a week. One account had used 60% of its week, the
        other 20%.
        Expectata: the first wasted nothing, because half a week has passed and it used more than half a week's quota.
        The second wasted 30%.
        Resultata if red: a gift of a new week counts as a loss of the old one."""
        def both(first, second, reset):
            return [self.codex(first, reset), dataclasses.replace(self.codex(second, reset), service="Codex METU")]
        total, parts = self.foot((0, both(0, 0, 168)), (83, both(60, 20, 168)), (84, both(0, 0, 252)))
        self.assertEqual((total, parts), ("30.0%", {"Codex": "0.0%", "METU Codex": "30.0%"}))

    def test_only_quota_that_expires_is_counted(self):
        """Replicata: Claude's five hours are over three times with little used, while its week goes on. Codex's reset
        time wobbles by a second. Duet's budget has no reset.
        Expectata: nothing has gone to waste, and Duet isn't listed.
        Resultata if red: every unused five hours count as much as a week, or a budget without an end counts as safe."""
        def cards(hours):
            burst = ud.Window("five_hour", 3, NOW + (hours // 5 * 5 + 5) * self.HOUR, 5 * 3600, burst=True)
            wobble = dt.timedelta(seconds=hours % 3)
            claude = quals.OutputQuals.claude_card("Claude plan", 30, 10)
            codex = self.codex(0, 160)
            codex.windows[0].resets_at += wobble
            return [dataclasses.replace(claude, windows=[burst, *claude.windows]), codex,
                    ud.Card("Claude Duet", [ud.Window("credit", 11, None)], NOW)]
        self.assertEqual(self.foot(*((hours, cards(hours)) for hours in range(0, 17, 2))),
                         ("0.0%", {"Claude": "0.0%", "Codex": "0.0%"}))

    def test_waste_outlasts_a_failed_reading_and_a_change_of_preference(self):
        """Replicata: METU's week ends at 80%, with Fable at 100% of its half. Then restart the dashboard while METU
        can't be read. Then set prefer_fable to true.
        Expectata: 20% of METU's week went to waste, each time.
        Resultata if red: the total drops when a login runs out, or depends on how the bars are divided."""
        def metu(total, fable, hours):
            card = quals.OutputQuals.claude_card("Claude METU", total, fable)
            for w in card.windows:
                w.resets_at = NOW + hours * self.HOUR
            return card
        weeks = [(1, [metu(80, 100, 2)]), (3, [metu(0, 0, 170)])]
        failed = (4, [ud.Card("Claude METU", [], NOW, error="HTTP 401")])
        for steps, preference in ((weeks, False), ([*weeks, failed], False), (weeks, True), ([*weeks, failed], True)):
            with self.subTest(failed=len(steps) > 2, prefer_fable=preference):
                self.assertEqual(self.foot(*steps, prefer_fable=preference), ("20.0%", {"METU": "20.0%"}))

    def test_graph_shows_the_total_and_whose_it_is(self):
        """Replicata: over four weeks METU leaves 40% each time and Codex 10%. Open the page on a phone and slide a finger
        along the graph at the foot.
        Expectata: the graph rises from nothing to the total, by the label on its axis, and fills a good part of its height.
        The finger reads the date, with its year, and the total then. Each account's part has the color of that account's
        bar and is as large as the list says. The largest comes first. Nothing sticks out.
        Resultata if red: the graph can't be read, or blames the wrong account."""
        def cards(week, used):
            claude = quals.OutputQuals.claude_card("Claude METU", used * 60, 0)
            for w in claude.windows:
                w.resets_at = NOW + week * self.WEEK
            return [claude, self.codex(used * 90, week * 168)]
        steps = [step for week in range(1, 6) for step in ((week * 168 - 167, cards(week, 0)), (week * 168 - 1, cards(week, 1)))][:9]
        total, parts = self.foot(*steps)
        self.assertEqual((total, [*parts.items()]), ("200.0%", [("METU", "160.0%"), ("Codex", "40.0%")]))
        at = NOW + steps[-1][0] * self.HOUR
        dom = browser_dom(self.page, at, """<output></output><script>
          document.body.style.width = '390px';
          const foot = document.querySelector('.waste'), plot = foot.querySelector('.plot'), box = plot.getBoundingClientRect();
          const color = (e, name) => getComputedStyle(e).getPropertyValue(name).trim();
          const read = share => {
            plot.dispatchEvent(new PointerEvent('pointerdown', {pointerType: 'touch', clientX: box.left + share * box.width, bubbles: true}));
            return [...plot.querySelectorAll('.callout-time, .usage-key')].map(e => e.textContent);
          };
          const reads = [0, .5, 1].map(read);
          const heights = [...foot.querySelectorAll('.area')].map(a => {
            const ys = Array.from(a.getAttribute('d').matchAll(/([0-9.]+),([0-9.]+)/g)).filter(m => Number(m[1]) > 99.99).map(m => Number(m[2]));
            return Math.max(...ys) - Math.min(...ys);
          });
          // Where the line ends, in percent of the graph's height, and what that stands for by the label on the axis.
          const line = foot.querySelector('polyline').points, height = 100 - line.getItem(line.numberOfItems - 1).y;
          const labeled = 100 - parseFloat(plot.style.getPropertyValue('--top'));
          const axis = [height, height / labeled * parseFloat(plot.dataset.level.replaceAll(',', ''))];
          document.querySelector('output').textContent = JSON.stringify([axis, reads, heights,
            ['.area', 'li'].map(part => [...foot.querySelectorAll(part)].map(e => color(e, '--accent'))),
            ['METU', 'Codex'].map(name => color([...document.querySelectorAll('.row')].find(r => r.querySelector('.name').textContent === name), '--accent')),
            foot.scrollWidth <= foot.clientWidth]);
        </script>""")
        (height, end), reads, heights, areas, rows, fits = json.loads(html.unescape(re.search("<output>(.*?)</output>", dom, re.S)[1]))
        self.assertAlmostEqual(end, 200, places=3)
        self.assertGreater(height, 40)
        self.assertEqual((reads[0][1], reads[-1][1]), ("0.0%", "200.0%"))
        self.assertIn(str(at.year), reads[-1][0])
        self.assertTrue(0 < float(reads[1][1].rstrip("%")) < 200, reads)
        self.assertAlmostEqual(heights[0] / heights[1], 4, places=3)
        self.assertEqual(areas, [rows, rows])
        self.assertTrue(fits)


class AccountQuals(unittest.TestCase):
    def test_provider_names_and_aliases(self):
        """Replicata: configure one dedicated login per provider, then give each a short name.
        Expectata: labels start with verified profile names. Overrides preserve login and history.
        Resultata if red: new users inherit somebody else's accounts or lose their graph on rename."""
        from pathlib import Path
        import runpy
        app = runpy.run_path(ud.SOURCE)
        settings = {"claude": {"first": {"config_dir": ".first", "org": "org-1"}},
                    "codex": {"second": {"home": ".second", "account": "acct-2"}}, "other": [],
                    "prefer_fable": True}
        h = Home(codex=False)
        h.fake_codex({".second": {"result": dict(quals.CODEX_FIXTURE, accountId="acct-2"),
                                   "profile": {"account": {"workspaceName": "North"}}}})
        h.write_login(".first", "FAKE-CLAUDE", "Claude plan")
        path = Path(h.dir, ".first", ".credentials.json")
        login = json.loads(path.read_text())
        login["claudeAiOauth"]["organizationUuid"] = "org-1"
        path.write_text(json.dumps(login))
        (path.parent / ".claude.json").write_text(json.dumps({
            "oauthAccount": {"organizationUuid": "org-1", "organizationName": "East & West"}}))
        with h.env(), mock.patch.dict(app["claude_card"].__globals__, fetch_json=fake_fetch):
            def read():
                app["configure_accounts"](**settings)
                self.assertEqual(set(app["readers"]()), {"first", "second"})
                cards = [read() for read in app["readers"]().values()]
                self.assertEqual([c.error for c in cards], [None, None])
                return {app["history_key"](c, w): app["bar_meta"](c, w.name)[0]
                        for c in cards for w in app["visible_windows"](c)}
            original = read()
            self.assertCountEqual(original.values(), ["East & West non-Fable", "East & West Fable", "North Codex"])
            settings["claude"]["first"]["short"] = "EW"
            settings["codex"]["second"]["short"] = "NC"
            renamed = read()
            self.assertEqual(original.keys(), renamed.keys())
            self.assertCountEqual(renamed.values(), ["EW non-Fable", "EW Fable", "NC"])

    def test_new_short_name_needs_no_new_reading(self):
        """Replicata: read a Claude and a Codex account that have no short name. Then give each one in the settings.
        Expectata: the readings at hand get the short names.
        Resultata if red: a row keeps its old name until its account is next read, for good if its login has run out."""
        import runpy
        app = runpy.run_path(ud.SOURCE)
        settings = {"claude": {"first": {"config_dir": ".first", "org": "org-1"}},
                    "codex": {"second": {"home": ".second", "account": "acct-2"}}, "other": [], "prefer_fable": False}
        cards = [app["Card"](service, [app["Window"](window, 10.0, NOW + dt.timedelta(days=1), 7 * 86400)], NOW, account_name=name)
                 for service, window, name in (("first", "seven_day", "East"), ("second", "168h", "North Codex"))]

        def names():
            app["configure_accounts"](**settings)
            return {app["bar_meta"](card, card.windows[0].name)[0] for card in cards}

        self.assertEqual(names(), {"East", "North Codex"})
        settings["claude"]["first"]["short"] = "EW"
        settings["codex"]["second"]["short"] = "NC"
        self.assertEqual(names(), {"EW", "NC"})

    def test_failed_reading_keeps_its_row(self):
        """Replicata: read a Claude and a Codex account that have no short name, then fail to read them, with
        one Claude bar and with two.
        Expectata: each row's graph keeps the key that its open state and its dragged place are stored under.
        Resultata if red: one failed read closes the graph and sends the row back to its old place."""
        import runpy
        app = runpy.run_path(ud.SOURCE)
        settings = {"claude": {"first": {"config_dir": ".first", "org": "org-1"}},
                    "codex": {"second": {"home": ".second", "account": "acct-2"}}, "other": []}
        card, week = app["Card"], lambda name: app["Window"](name, 10.0, NOW + dt.timedelta(days=1), 7 * 86400)
        for prefer_fable in (False, True):
            app["configure_accounts"](**settings, prefer_fable=prefer_fable)
            read = [card("first", [week("seven_day"), week("Fable weekly")], NOW, account_name="East"),
                    card("second", [week("168h")], NOW, account_name="North Codex")]
            failed = [card(c.service, [], NOW, error="HTTP 500") for c in read]
            keys = [sorted(re.findall(r'data-trend="(trend/[^"]+)"', app["html_page"](cards, at=NOW))) for cards in (read, failed)]
            with self.subTest(prefer_fable=prefer_fable):
                self.assertEqual(len(keys[0]), 2 + prefer_fable)
                self.assertEqual(*keys)

    def test_account_without_limits_keeps_its_name(self):
        """Replicata: Codex reports no recurring limits for an account that has no short name.
        Expectata: its row goes by the workspace's name, as it does while there are limits.
        Resultata if red: the row takes the account's folder for a name, unlike the token table below it."""
        import runpy
        app = runpy.run_path(ud.SOURCE)
        app["configure_accounts"](claude={}, codex={"work": {"home": ".codex-work", "account": "acct-1"}}, other=[],
                                  prefer_fable=False)
        week = app["Window"]("168h", 10.0, NOW + dt.timedelta(days=1), 7 * 86400)
        names = [list(quals.OutputQuals.rows(app["html_page"](
            [app["Card"]("work", windows, NOW, account_name="North Codex")], at=NOW))) for windows in ([week], [])]
        self.assertEqual(names, [["North Codex"], ["North Codex"]])

    def test_duplicate_account(self):
        """Replicata: give one service key to Claude and Codex.
        Expectata: refuse the ambiguous configuration. Resultata if red: one reader silently wins."""
        import runpy
        app = runpy.run_path(ud.SOURCE)
        with self.assertRaises(AssertionError):
            app["configure_accounts"](claude={"x": {"config_dir": ".a", "org": "a"}},
                                      codex={"x": {"home": ".b", "account": "b"}}, other=[], prefer_fable=True)
