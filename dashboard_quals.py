"""Browser interactions, overlapping refreshes and login isolation."""
import contextlib
import dataclasses
import datetime as dt
import html
import itertools
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import unittest
from unittest import mock

import quals
from quals import NOW, AGY_FIXTURE, CLAUDE_FIXTURE, FRESH, Home, browser_dom, browser_posts, fake_fetch
import golemetry
import guts


def inspect_page(cards, checks):
    """Collect values from the rendered page without matching the prose around them."""
    script = """<script>
    const result = document.createElement('output');
    const read = () => {""" + checks + """};
    result.textContent = JSON.stringify(read());
    document.body.append(result);
    </script>"""
    dom = browser_dom(guts.html_page(cards, at=NOW), NOW, script)
    return json.loads(html.unescape(re.search(r'<output>(.*?)</output>', dom, re.S)[1]))


def inspect_window(page, checks, *conditions):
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
    dom = browser_dom("<!doctype html><html><head><script></script></head><body></body></html>", NOW, script, *conditions)
    return json.loads(html.unescape(re.search(r'<output>(.*?)</output>', dom, re.S)[1]))


def inspect_themes(page, checks):
    """What inspect_page's kind of `checks` returns for a page in light mode, and in dark mode."""
    script = "<output></output><script>document.querySelector('output').textContent = JSON.stringify((() => {" + checks + "})());</script>"
    return [json.loads(html.unescape(re.search("<output>(.*?)</output>", browser_dom(page, NOW, script, *theme), re.S)[1]))
            for theme in ([], [quals.DARK])]


# For the scripts of inspect_window: the left, top, right and bottom end of what an element paints, its shadows included.
REACH = r"""
          const reach = element => {
            const {left, top, right, bottom} = element.getBoundingClientRect(), ends = [[left], [top], [right], [bottom]];
            const shadows = view.getComputedStyle(element).boxShadow.matchAll(/(\S+)px (\S+)px \S+px (\S+)px/g);
            for (const [x, y, spread] of Array.from(shadows, m => m.slice(1).map(Number)))
              [left + x - spread, top + y - spread, right + x + spread, bottom + y + spread].forEach((end, i) => ends[i].push(end));
            return ends.map((of, i) => Math[i < 2 ? 'min' : 'max'](...of));
          };
"""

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
          const colors = value => value.match(/(rgba?|color|oklch)\([^()]*\)/g) ?? [];
"""


class DashboardQuals(unittest.TestCase):
    def test_short_limit_affects_only_its_models(self):
        """Replicata: Gemini's short limit runs out while the other Antigravity models are available.
        Expectata: the usable group leads. Only Gemini dims, with the correct live wait.
        Resultata if red: the fastest-looking quota can't actually be used, or its neighbor looks blocked."""
        windows, _ = guts.parse_antigravity(AGY_FIXTURE)
        weekly, burst, other, other_burst = windows
        burst.used_pct = 100
        weekly.used_pct = 2
        c = guts.Card("Antigravity", windows, NOW)
        self.assertEqual([r.window for r in guts.priority_rows([c], NOW)[0]], [other, weekly])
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
        windows, _ = guts.parse_claude(CLAUDE_FIXTURE)
        windows[0].used_pct = 100
        card = guts.Card("Claude Team", windows, NOW)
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
        self.assertEqual(actual, [guts.L["fable_limit"], True, False, None,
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
          document.body.style.padding = '200px 0 3000px';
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
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 10, 16)], at=NOW).replace(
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
        cards = [guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW), guts.Card("Claude Team", guts.parse_claude(quals.TEAM_FIXTURE)[0], NOW),
                 guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW), guts.Card("OpenAI Codex", guts.parse_codex(quals.CODEX_FIXTURE)[0], NOW),
                 guts.Card("Codex Team", guts.parse_codex(quals.CODEX_TEAM_FIXTURE)[0], NOW)]
        self.addCleanup(guts.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        for preference, options in ((True, {}), (False, {}), (False, dict(public_url="https://example.org/"))):
            guts.configure_accounts(**quals.ACCOUNTS, prefer_fable=preference)
            with self.subTest(prefer_fable=preference, **options):
                clocks, jumps = inspect_window(guts.html_page(cards, at=NOW, **options), """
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

    def test_letters_of_a_countdown_stay_put(self):
        """Replicata: watch a week, its five hours and the age of its reading while their seconds, and then the countdowns'
        minutes, go from two digits to one.
        Expectata: the letters after the numbers stay where they are.
        Resultata if red: the whole text jumps sideways, twice a minute in each row."""
        left = dt.timedelta(hours=3, minutes=11, seconds=5)
        card = guts.Card("OpenAI Codex", [guts.Window("5h", 10, NOW + left, 5 * 3600, burst=True),
                                          guts.Window("168h", 20, NOW + left + dt.timedelta(days=2), 7 * 86400)], NOW)
        places = inspect_window(guts.html_page([card], at=NOW), """
          const letters = time => Array.from(time.childNodes, part => part.firstChild ?? part).flatMap(text => [...text.data].flatMap((c, i) => {
            const letter = doc.createRange();
            letter.setStart(text, i);
            letter.setEnd(text, i + 1);
            return /[dhms]/.test(c) ? [c, Math.round(10 * letter.getBoundingClientRect().left)] : [];
          }));
          return [65, 115, 175].map(seconds => {
            at(1280, 800, seconds);
            return Array.from(doc.querySelectorAll('.row time'), letters);
          });
        """)
        first, *later = places
        self.assertEqual([time[::2] for time in first], [["d", "h", "m", "s"], ["h", "m", "s"], ["m", "s"]])
        self.assertEqual(later, [first, first])

    def test_five_hours_that_have_not_started_take_no_line_of_their_own(self):
        """Replicata: open the dashboard 390 pixels wide while Team Codex's five hours haven't started, so that their bar has no
        countdown. Then open it while Team Codex has no five-hour limit.
        Expectata: each time the row is as tall as it is without that bar.
        Resultata if red: the small bar is on a line of its own."""
        week = quals.OutputQuals.codex_week("Codex Team", 38)
        idle = dataclasses.replace(week, windows=[guts.Window("5h", 0.0, None, 5 * 3600, burst=True), *week.windows])
        for card in (idle, week):
            with self.subTest(windows=len(card.windows)):
                self.assertEqual(*inspect_window(guts.html_page([card], at=NOW), """
                  at(390, 800);
                  const row = doc.querySelector('.row'), height = row.offsetHeight;
                  row.querySelector('.burst').remove();
                  return [height, row.offsetHeight];
                """))

    def test_row_without_a_five_hour_limit_has_a_fainter_bar(self):
        """Replicata: open the dashboard with Codex, whose five hours are at 0%, with Copilot, which has no such limit, and with
        Team Codex, which has no other limit. Click each five-hour bar.
        Expectata: Copilot's small bar is right below Codex's but fainter. Its tooltip has no percentage, and the click sets no
        alarm. Team Codex's small bar has the percentage of its large one.
        Resultata if red: something seems to be missing on Copilot's row. Or it looks as if it had five hours that nobody has
        used. Or a small bar says that it knows of no limit, on the very row of that limit."""
        week = quals.OutputQuals.codex_week("OpenAI Codex", 35)
        short = guts.Window("5h", 0.0, None, 5 * 3600, burst=True)
        [empty, none, lone] = inspect_page([
            dataclasses.replace(week, windows=[short, *week.windows]),
            guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW),
            guts.Card("Codex Team", [dataclasses.replace(short, used_pct=12, resets_at=NOW + dt.timedelta(hours=3))], NOW)], """
          return ['Codex', 'Copilot', 'Team Codex · 5h'].map(name => {
            const row = [...document.querySelectorAll('.row')].find(row => row.querySelector('.name').textContent === name);
            const small = row.querySelector('.burst'), {left, width} = small.getBoundingClientRect();
            const ink = Number(getComputedStyle(small.querySelector('i')).opacity);
            small.click();
            return {place: [left, width], ink, tip: small.dataset.tip, alarm: small.ariaPressed};
          });
        """)
        self.assertEqual(empty["place"], none["place"])
        self.assertTrue(0 < none["ink"] < empty["ink"], (none["ink"], empty["ink"]))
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
        page = guts.html_page([c, d], at=NOW)
        page = page.replace('</script>', """
        document.querySelectorAll('.row [data-refresh]').forEach(button => button.click());
        </script>""")
        self.assertCountEqual(browser_posts(page, NOW, 1), [guts.refresh_path(s.service) for s in [c, d]])

    def test_slow_reader_does_not_block_another_or_undo_its_update(self):
        """Replicata: hold a Codex read open, then refresh a different login.
        Expectata: second response completes promptly. Both new values survive the later write.
        Resultata if red: independent reads queue behind one another or the slow response undoes the fast one."""
        for path in ("/poll", guts.refresh_path("OpenAI Codex")):
            with self.subTest(path=path):
                self.overlap(path)

    def overlap(self, path):
        slow, fast = "OpenAI Codex", "Codex Team"
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def wait():
            entered.set()
            assert release.wait(8)
            return quals.OutputQuals.codex_week(slow, 37)
        # When polling, read the fast login first. Its second reading must win even
        # when publication of the first one is delayed by a slow unrelated service.
        values = iter([12, 29] if path == "/poll" else [29])
        reads = {fast: lambda: quals.OutputQuals.codex_week(fast, next(values)), slow: wait}
        with Home().env(), mock.patch.object(guts, "readers", return_value=reads), mock.patch.object(guts, "now", return_value=NOW):
            stale = NOW - dt.timedelta(seconds=guts.POLL_S)
            handler = golemetry.make_handler([quals.OutputQuals.codex_week(s, 3) for s in reads], stale)
            results = {}

            def click(service):
                route = path if service == slow else guts.refresh_path(service)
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
        h = Home(team=False)
        h.write_login(".claude-team", "OLD", "Claude Team", int((NOW.timestamp()+60)*1000))
        exe = h.fake_claude({"accessToken": "FAKE-TEAM", "expiresAt": FRESH})
        with h.env(), mock.patch.object(guts, "now", return_value=NOW), mock.patch.object(guts, "fetch_json", fake_fetch):
            cards = [guts.claude_card(name) for name in guts.CLAUDE_LOGINS]
            for card in cards:
                self.assertIsNone(card.error)
            self.assertEqual(h.claude_runs(), [[exe, os.path.join(h.dir, ".claude-team")]])
            self.assertNotIn("FAKE-TEAM", guts.html_page(cards, at=NOW))

    def test_quota_that_the_others_have_used_is_hatched(self):
        """Replicata: Team's week is 75.2% used with Fable at 40% of its limit, which is 20% of the week. So other models
        have used 55.2%, which is 5.2 points past the orange bracket. A Codex week is on the page too.
        Expectata: the last 10.4% of the Fable bar is hatched in the other models' color, flush with its right end, beside a
        fill still 40% wide. The last 20% of the non-Fable bar is hatched in Fable's color, beside a fill 55.2% wide. No line
        of the hatching stands out from the empty bar as much as the fill does. The Codex bar has none.
        Resultata if red: nothing on a bar shows that part of it can no longer be used, or it outshouts the use beside it,
        which is hideous."""
        claude = quals.OutputQuals.claude_card("Claude Team", 75.2, 40)
        codex = quals.OutputQuals.codex_week("OpenAI Codex", 50)
        values = inspect_page([claude, codex], CONTRAST + r"""
          return [...document.querySelectorAll('.row')].map(r => {
            const clip = r.querySelector('.clip'), lost = getComputedStyle(clip, '::before'), fill = r.querySelector('.fill');
            const bare = [getComputedStyle(clip).backgroundColor], ground = [...bare, lost.backgroundColor];
            const lines = colors(lost.backgroundImage).map(c => [...ground, c]);
            const most = below => Math.max(...lines.map(line => contrast(below, line)));
            // The browser writes a mixed color's red, green and blue from 0 to 1.
            const hue = c => c.match(/[\d.]+/g).slice(0, 3).map(n => Math.round(c.startsWith('color') ? 255 * n : n)).join();
            const hues = css => [...new Set(colors(css).map(hue))];
            return [r.querySelector('.name').innerText.trim(), parseFloat(lost.width) / clip.clientWidth || 0,
                    most(ground), most(bare), contrast(bare, [getComputedStyle(fill).backgroundColor]),
                    lost.right, fill.offsetWidth / clip.clientWidth, hues(lost.backgroundImage), hues(getComputedStyle(fill).backgroundColor)];
          });
        """)
        rows = {name: rest for name, *rest in values}
        fable, other = (guts.BAR_META["Claude Team", name][0] for name in ("Fable weekly", "seven_day"))
        for label, whose, part, use in ((fable, other, 0.104, 0.40), (other, fable, 0.2, 0.552)):
            with self.subTest(label):
                lost, line, loud, fill, right, filled, hue, _ = rows[label]
                self.assertAlmostEqual(lost, part, places=2)
                self.assertIsNotNone(line, "no hatching")
                self.assertTrue(1.5 < line and loud < fill, (line, loud, fill))
                self.assertEqual(right, "0px")
                self.assertAlmostEqual(filled, use, places=2)
                self.assertEqual(hue, rows[whose][-1])
        self.assertEqual(rows["Codex"][0], 0)

    def test_non_fable_bar_is_the_whole_week(self):
        """Replicata: halfway through the week, Team's models other than Fable have used 55.2% of it and the personal plan's
        30%. Fable has used 20% of each week.
        Expectata: both bars stand for the whole week, with the orange bracket in the middle, where Fable's half begins to
        be used up. Team's pink fill runs past it. The pace tick is halfway to the bracket.
        Resultata if red: the bar doesn't show how much the other models can use if nobody cares about Fable, or where to
        stop if somebody does (asked Dec 24)."""
        cards = [quals.OutputQuals.claude_card("Claude Team", 75.2, 40), quals.OutputQuals.claude_card("Claude plan", 50, 40)]
        values = inspect_page(cards, """
          return [...document.querySelectorAll('.row:has(.fable-limit)')].map(r => {
            const box = s => r.querySelector(s).getBoundingClientRect(), bar = box('.clip');
            const at = x => (x - bar.left) / bar.width, bracket = box('.fable-limit'), tick = box('.now');
            return [at((bracket.left + bracket.right) / 2), at(box('.fill').right), at((tick.left + tick.right) / 2)];
          });
        """)
        for (bracket, filled, tick), used in zip(sorted(values, key=lambda v: -v[1]), (0.552, 0.30), strict=True):
            with self.subTest(used=used):
                self.assertAlmostEqual(bracket, 0.5, places=2)
                self.assertAlmostEqual(filled, used, places=2)
                self.assertAlmostEqual(tick / bracket, 0.5, places=2)

    def test_graph_hatches_the_lost_top(self):
        """Replicata: Team's week is 75.2% used with Fable at 40% of its limit, so 10.4% of the Fable bar and 20% of the
        non-Fable bar are hatched as lost. Open each row's graph.
        Expectata: the top of either graph, from the 100% line down and across its whole width, has its bar's hatching, as
        high as the bar's is wide.
        Resultata if red: the graph shows the whole range up to 100% as reachable while the bar above it
        shows the end as lost, as in the screenshot of Dec 20."""
        card = quals.OutputQuals.claude_card("Claude Team", 75.2, 40)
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
        fable, other = (guts.BAR_META["Claude Team", name][0] for name in ("Fable weekly", "seven_day"))
        for label, lost in ((fable, 0.104), (other, 0.2)):
            with self.subTest(label):
                height, top, width, paint, bar_paint = rows[label]
                self.assertAlmostEqual(height, lost, places=2)
                self.assertAlmostEqual(top, 0, delta=0.5)
                self.assertAlmostEqual(width, 1, places=2)
                self.assertEqual(paint, bar_paint)

    def test_pace_aims_at_what_fable_can_still_use(self):
        """Replicata: halfway through Team's week, other models have taken 10.4% of Fable's half. Open the
        Fable graph and move to its right edge.
        Expectata: on pace means using up the remaining 89.6% by the reset. The red line ends there, at the
        lower edge of the hatching, the readout says 89.6%, and the bar's tick stands at half of that.
        Resultata if red: the pace asks for quota that Fable can no longer use."""
        card = quals.OutputQuals.claude_card("Claude Team", 75.2, 40)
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

    def test_pace_of_the_other_models_aims_at_the_bracket(self):
        """Replicata: Fable has used 40% of its limit, and the other models nothing yet. Open the graph of those, and move to its
        right edge.
        Expectata: the red line ends where the orange one does, halfway up, and the readout says 50.0%.
        Resultata if red: the page asks for a pace at which the other models use up a part of Fable's half, as if nobody wanted
        to max Fable out."""
        level, readout, bracket = inspect_page([quals.OutputQuals.claude_card("Claude Team", 20, 40)], """
          const row = document.querySelector('.row:has(.fable-limit)');
          row.querySelector('summary').click();
          const plot = row.querySelector('.plot'), box = plot.getBoundingClientRect(), line = plot.querySelector('.limit').getBoundingClientRect();
          plot.focus();
          plot.dispatchEvent(new KeyboardEvent('keydown', {key: 'End'}));
          return [Number(plot.querySelector('.target').getAttribute('y2')), plot.querySelector('.pace-key').textContent,
                  100 * ((line.top + line.bottom) / 2 - box.top) / box.height];
        """)
        self.assertEqual((level, readout), (50, "50.0%"))
        self.assertAlmostEqual(bracket, level, delta=0.5)

    def test_graph_has_the_scale_of_its_bar(self):
        """Replicata: Fable has used 40% of its limit and the other models 55.2% of Team's week, so 10.4% of the Fable bar are lost.
        Copilot's quota is for a month. Codex's week is at 150%, which makes the quota two thirds of its bar. Open all graphs, in a
        wide window and on a phone.
        Expectata: a graph starts right below the ticks of its bar, at the bar's left end. It is as wide as the part of the bar that
        the pace tick divides up, and both are divided into the same days: the bar by notches in the color of the page, the graph by
        lines. So the latest reading is right below the tick, where the pale stretch from the fill to the tick ends, too.
        Resultata if red: a bar and the graph below it show the same reading at two different places."""
        cards = [quals.OutputQuals.claude_card("Claude Team", 75.2, 40), quals.OutputQuals.codex_week("OpenAI Codex", 150),
                 guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)]
        rows = inspect_window(guts.html_page(cards, at=NOW), CONTRAST + """
          doc.querySelectorAll('.trend').forEach(d => d.open = true);
          const page = view.getComputedStyle(doc.body).backgroundColor;
          return [1280, 390].flatMap(width => {
            at(width, 1220);
            return Array.from(doc.querySelectorAll('.row'), row => {
              const box = s => row.querySelector(s).getBoundingClientRect(), middle = b => (b.left + b.right) / 2;
              const [bar, scale, graph] = ['.row-meter', '.scale', 'figure'].map(box);
              const days = ['.row-meter', 'figure'].map(s => Number(view.getComputedStyle(row.querySelector(s)).getPropertyValue('--days')));
              const tick = middle(box('.now'));
              const lines = [['.clip', '::after'], ['.plot']].map(([s, part]) => Math.max(
                ...colors(view.getComputedStyle(row.querySelector(s), part).backgroundImage.split('repeating').at(-1))
                  .map(c => contrast([page, 'red'], [page, 'red', c]))));
              const notches = parseFloat(view.getComputedStyle(row.querySelector('.clip'), '::after').width);
              return {days, lines, off: [graph.top - scale.bottom, graph.left - bar.left, graph.width - scale.width, notches + 1 - scale.width,
                                  middle(box('.plot i')) - tick, box('.due').right - tick], share: scale.width / bar.width};
            });
          });
        """)
        self.assertEqual(sorted(tuple(row["days"]) for row in rows), [(7, 7)] * 6 + [(31, 31)] * 2)
        self.assertEqual({round(row["share"], 2) for row in rows}, {1, 0.9, 0.5, 0.67})
        for row in rows:
            self.assertLessEqual(max(map(abs, row["off"])), 1, row)
            self.assertGreater(min(row["lines"]), 1.1, row)

    def test_dates_below_the_narrowest_graph_stay_apart(self):
        """Replicata: the models other than Fable have used 95% of Team's week, so Fable can only get to 10% of its limit. Open both
        graphs on a phone 320 pixels wide.
        Expectata: there is room between the two dates below each graph.
        Resultata if red: a graph is as narrow as what is left of its bar, with the two dates on top of each other."""
        gaps = inspect_window(guts.html_page([quals.OutputQuals.claude_card("Claude Team", 97, 4)], at=NOW), """
          at(320, 800);
          return Array.from(doc.querySelectorAll('.row'), row => {
            row.querySelector('.trend').open = true;
            const [start, end] = Array.from(row.querySelectorAll('.dates span'), date => {
              const text = doc.createRange();
              text.selectNodeContents(date);
              return text.getBoundingClientRect();
            });
            return end.left - start.right;
          });
        """)
        self.assertEqual(len(gaps), 2)
        self.assertGreaterEqual(min(gaps), 3)

    def test_graph_has_a_line_at_every_quarter_of_the_quota(self):
        """Replicata: open the graph of a week that is at 35%, that of one at 150%, and that of one whose
        end isn't known.
        Expectata: faint level lines at 25, 50, 75 and 100% of each quota. The graphs are at least 135 pixels high, as they were before
        they got as wide as the bars. The last one has no lines for days.
        Resultata if red: how high the usage was on another day, or in the week before, can only be guessed (seen Dec 24)."""
        endless = guts.Card("GitHub Copilot", [guts.Window("month", 35, None, 30 * 86400)], NOW)
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 35), quals.OutputQuals.codex_week("Codex Team", 150), endless]
        plots = inspect_page(cards, CONTRAST + """
          const page = getComputedStyle(document.body).backgroundColor;
          return Object.fromEntries(Array.from(document.querySelectorAll('.row'), row => {
            const {backgroundImage, backgroundSize, backgroundPosition, backgroundColor} = getComputedStyle(row.querySelector('.plot'));
            const paper = [page, backgroundColor];
            const [size, place] = [backgroundSize, backgroundPosition].map(layers => parseFloat(layers.split(',')[0].split(' ')[1]));
            row.querySelector('summary').click();
            return [row.querySelector('.name').textContent, {
              height: row.querySelector('.plot').getBoundingClientRect().height,
              heights: [1, 2, 3, 4].map(i => place - i * size),
              day: Math.max(...Array.from(backgroundImage.split('repeating')[1].matchAll(/([0-9.]+)%/g), m => Number(m[1]))),
              strength: Math.max(...colors(backgroundImage.split('repeating')[0]).map(c => contrast(paper, [...paper, c])))}];
          }));
        """)
        self.assertEqual(len(plots), 3)
        names = [guts.bar_meta(card, card.windows[0].name)[0] for card in cards]
        for name, ceiling, days in zip(names, (100, 150, 100), (True, True, False), strict=True):
            for height, share in zip(plots[name]["heights"], (25, 50, 75, 100), strict=True):
                self.assertAlmostEqual(height, 100 - 100 * share / ceiling, places=2)
            self.assertTrue(1.05 < plots[name]["strength"] < 1.5, plots[name])
            self.assertGreaterEqual(plots[name]["height"], 135)
            self.assertEqual(plots[name]["day"] <= 100, days)

    def test_bracket_stands_out_from_a_fill_of_its_brightness(self):
        """Replicata: non-Fable use has passed the orange bracket, so the bracket is on the pink fill. Look at it in light and in
        dark mode.
        Expectata: the bracket has an edge that contrasts with both.
        Resultata if red: orange and pink are equally bright, so for many eyes there is no bracket."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude Team", 90, 40)], at=NOW)
        (light, on_light), (dark, on_dark) = inspect_themes(page, CONTRAST + """
          const row = [...document.querySelectorAll('.row')].find(r => r.querySelector('.fable-limit'));
          const bracket = getComputedStyle(row.querySelector('.fable-limit'), '::before'), [edge] = colors(bracket.filter);
          return [getComputedStyle(document.body).backgroundColor,
                  [bracket.borderRightColor, getComputedStyle(row.querySelector('.fill')).backgroundColor].map(c => contrast([edge], [c]))];
        """)
        self.assertNotEqual(light, dark)
        self.assertGreaterEqual(min(on_light + on_dark), 3)

    def test_used_up_five_hours_stand_out(self):
        """Replicata: open the dashboard with Codex's five hours 99% used, and with Team Codex's used up, in light and in dark mode.
        Expectata: Team Codex's thin bar has the color of its triangle, although the large one is gray, and its countdown stands
        out more than Codex's. Both can be read.
        Resultata if red: the row is gray, but nothing shows that it waits for its five hours, or the countdown to their end is
        hard to read."""
        cards = [guts.Card(service, [guts.Window("5h", used, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True),
                                     guts.Window("168h", 40, NOW + dt.timedelta(days=3), 7 * 86400)], NOW, allowed=used < 100)
                 for service, used in (("OpenAI Codex", 99), ("Codex Team", 100))]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              return Object.fromEntries([...document.querySelectorAll('.row')].map(row => {
                const style = (s, part) => getComputedStyle(row.querySelector(s), part), page = getComputedStyle(document.body).backgroundColor;
                return [row.classList.contains('waiting'), {
                  same: contrast([style('.burst i', '::before').backgroundColor], [style('summary', '::before').borderLeftColor]),
                  gray: ['.burst i', '.row-meter'].map(s => style(s).filter), digits: contrast([style('.burst').color], [page])}];
              }));
            """):
            ready, waits = theme["false"], theme["true"]
            self.assertAlmostEqual(waits["same"], 1, places=2)
            self.assertEqual(waits["gray"], ["none", "grayscale(1)"])
            self.assertGreater(waits["digits"], 1.5 * ready["digits"])
            self.assertGreaterEqual(ready["digits"], 4.5)

    def test_rows_of_signed_in_accounts_stand_out(self):
        """Replicata: Codex and Claude Code are signed in to Team, whose five hours are used up. The personal Codex account can be
        used. Look at the rows in light and in dark mode.
        Expectata: Team's rows are tinted from one edge of the window to the other, with a strip in the color of their bar at the
        left one. All names contrast with what is behind them, and so do the other colors that text can have beside a bar. The
        empty parts of both bars can be told from the row. What is behind the five-hour countdown looks like the row.
        Resultata if red: the account in use can't be told from the others, or only by its name, or its row is hard to read."""
        cards = [dataclasses.replace(card, windows=[*card.windows, guts.Window("5h", used, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True)])
                 for card, used in ((quals.OutputQuals.codex_week("OpenAI Codex", 40), 9), (quals.OutputQuals.codex_week("Codex Team", 40), 100),
                                    (quals.OutputQuals.claude_card("Claude Team", 40, 20), 100))]
        for theme in inspect_themes(guts.html_page(cards, at=NOW, active={"Codex Team", "Claude Team"}), CONTRAST + """
              // Without the scrollbar that some computers show.
              const page = getComputedStyle(document.body).backgroundColor, width = document.documentElement.clientWidth;
              return [...document.querySelectorAll('.row')].map(row => {
                const {borderImageSource, borderImageOutset} = getComputedStyle(row), {left, right} = row.getBoundingClientRect();
                const [strip = page, tint = page] = [...new Set(colors(borderImageSource))], beyond = parseFloat(borderImageOutset.split(' ').at(-1));
                const tracks = ['.clip', '.burst i'].map(bar => getComputedStyle(row.querySelector(bar)));
                const texts = ['--text-muted', '--stale', '--err'].map(name => tracks[0].getPropertyValue(name));
                const ground = getComputedStyle(row.querySelector('.burst'));
                return {active: row.classList.contains('is-active'), edges: [left - beyond, width - right - beyond],
                        strip: contrast([page, strip], [page]), tint: contrast([page, tint], [page]),
                        ground: contrast(['red', ground.backgroundColor, ...new Set(colors(ground.backgroundImage))], [page, tint]),
                        track: Math.min(...tracks.map(t => contrast([page, tint, t.backgroundColor, ...new Set(colors(t.backgroundImage))], [page, tint]))),
                        text: Math.min(...[getComputedStyle(row.querySelector('.name')).color, ...texts].map(c => contrast([c], [page, tint])))};
              });
            """):
            self.assertEqual(sorted(row["active"] for row in theme), [False, True, True, True])
            for row in theme:
                with self.subTest(row):
                    self.assertGreaterEqual(row["text"], 4.5)
                    self.assertGreaterEqual(row["track"], 1.18)
                    self.assertAlmostEqual(row["ground"], 1, places=2)
                    self.assertEqual((row["strip"] >= 3, row["tint"] >= 1.1, row["edges"] == [0, 0]), (row["active"],) * 3)

    def test_failed_row_in_use_has_the_bars_of_a_failed_row(self):
        """Replicata: Codex is signed in to Team. Both Codex accounts have a five-hour limit, and neither can be read any more. Look at the
        rows in light and in dark mode.
        Expectata: the empty parts of the bars are tinted red, the same in both rows.
        Resultata if red: the bars of the account in use have the color of its row, and only a dashed line says that it failed."""
        read = quals.OutputQuals.codex_week("Codex Team", 35)
        short = guts.Window("5h", 9, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True)
        cards = [dataclasses.replace(read, service=service, windows=[short, *read.windows], error="HTTP 500") for service in guts.CODEX_LOGINS]
        for theme in inspect_themes(guts.html_page(cards, at=NOW, active={"Codex Team"}), CONTRAST + """
              return Array.from(document.querySelectorAll('.row :is(.clip, .burst i)'), bar => {
                const {backgroundColor, backgroundImage} = getComputedStyle(bar);
                luminance([getComputedStyle(document.body).backgroundColor, backgroundColor, ...new Set(colors(backgroundImage))]);
                return [...canvas.getImageData(0, 0, 1, 1).data];
              });
            """):
            self.assertEqual((len(theme), len(set(map(tuple, theme)))), (4, 1), theme)
            red, green, blue, _ = theme[0]
            self.assertGreaterEqual(red - max(green, blue), 5)

    def test_every_row_has_a_thin_bar_that_shows(self):
        """Replicata: Copilot, which has no five-hour limit, can't be read any more, and neither can Codex, whose five hours haven't
        begun. Team's login has run out. Duet has no five-hour limit either. Look at their rows in light and in dark mode.
        Expectata: each has a thin bar that can be told from the page.
        Resultata if red: a row that failed seems to have a part less than the others."""
        week = guts.Window("seven_day", 50, NOW + dt.timedelta(days=5), 7 * 86400)
        cards = [guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW, error="HTTP 500"),
                 guts.Card("OpenAI Codex", [guts.Window("5h", 0, None, 5 * 3600, burst=True), dataclasses.replace(week, name="168h")], NOW,
                           error="HTTP 500"),
                 guts.Card("Claude Team", [guts.Window("five_hour", 0, None, 5 * 3600, burst=True), week], NOW, error="HTTP 401",
                           sign_in="claude auth login"),
                 guts.Card("Claude Duet", [guts.Window("credit", 40, None)], NOW)]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              const page = getComputedStyle(document.body).backgroundColor;
              return Array.from(document.querySelectorAll('.burst i'), bar => {
                const {backgroundColor, opacity} = getComputedStyle(bar);
                // The filter that makes it gray leaves its lightness as it is.
                return contrast([page], [page, `color-mix(in srgb, ${backgroundColor} ${100 * opacity}%, transparent)`]);
              });
            """):
            self.assertEqual(len(theme), 4)
            self.assertGreaterEqual(min(theme), 1.08, theme)

    def test_signed_in_account_stands_out_in_a_high_contrast_theme(self):
        """Replicata: Codex is signed in to Team. Turn on a high-contrast theme, which replaces all colors by a few.
        Expectata: Team's name has another background than that of the personal account. The page's own tint is gone.
        Resultata if red: the account in use can't be told from the other one, or its row is pale on a theme's black."""
        cards = [quals.OutputQuals.codex_week(service, 40) for service in ("OpenAI Codex", "Codex Team")]
        rows = inspect_window(guts.html_page(cards, at=NOW, active={"Codex Team"}), """
          return [...doc.querySelectorAll('.row')].map(row =>
            [view.getComputedStyle(row).borderImageSource, view.getComputedStyle(row.querySelector('.name')).backgroundColor]);
        """, quals.HIGH_CONTRAST)
        tints, backgrounds = zip(*rows)
        self.assertEqual((set(tints), len(set(backgrounds))), ({"none"}, 2))

    def test_graph_marks_the_bracket_level(self):
        """Replicata: Team's week is 75.2% used with Fable at 40% of its limit, so non-Fable stands at 55.2%, past the orange
        bracket at 50%. A Codex week is on the page too. Open each row's graph.
        Expectata: the non-Fable graph draws a horizontal line in the bracket's color at 50%, halfway up, across its whole
        width. The Fable and Codex graphs draw none.
        Resultata if red: the graph doesn't show where non-Fable use starts taking Fable's quota, which
        is what the bracket on the bar above it marks."""
        cards = [quals.OutputQuals.claude_card("Claude Team", 75.2, 40), quals.OutputQuals.codex_week("OpenAI Codex", 50)]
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
        fable, other = (guts.BAR_META["Claude Team", name][0] for name in ("Fable weekly", "seven_day"))
        thick, level, width, color, bracket_color = rows[other]
        self.assertGreater(thick, 0)
        self.assertAlmostEqual(level, 0.5, places=2)
        self.assertAlmostEqual(width, 1, places=2)
        self.assertEqual(color, bracket_color)
        self.assertEqual([rows[label][0] for label in (fable, "Codex")], [0, 0])

    def test_labels_stay_put_and_legible_on_the_bar(self):
        """Replicata: view bars from empty to overfull at desktop and phone widths, including one spent by other
        models, one blocked by its short limit, an idle one, an untimed one, and one that couldn't be read again.
        Expectata: the percentage always starts at the left end of the bar and the countdown always ends at
        the right end, and they don't touch. The part of a label that the fill has passed contrasts with the
        fill, the rest contrasts with the track, also where the bar shows what an even pace would have used and on the
        lines of the hatching for lost quota, and the two parts meet exactly where the fill ends. Ticks and the bracket are
        whole right beside a label. Behind it they leave out its digits and nothing else.
        Resultata if red: a label wanders, or can't be read while the end of the fill is passing it, or a tick runs through its
        digits, or is cut off where there are none."""
        def codex(used, days, **state):
            reset = None if days is None else NOW + dt.timedelta(days=days, hours=23)
            return guts.Card("OpenAI Codex", [guts.Window("168h", used, reset, 7 * 86400)], NOW,
                             account_name=f"{used} {days} {state}", **state)
        cards = [codex(used, 6) for used in (0, 1, 4, 50, 88, 95, 100)]
        cards += [codex(94, 6, allowed=False), codex(94, -4), codex(94, None), codex(94, 0), codex(1, 1, error="HTTP 500"),
                  guts.Card("Claude Duet", [guts.Window("credit", 5, None, edit_value="25/500")], NOW),
                  quals.OutputQuals.claude_card("Claude Team", 75.2, 40), quals.OutputQuals.claude_card("Claude plan", 100, 4)]
        count, wrong = inspect_page(cards, CONTRAST + r"""
          const wrong = [], rows = document.querySelectorAll('.row');
          // How far the characters of a label reach above and below their baseline.
          canvas.font = `500 12px ${getComputedStyle(document.body).fontFamily}`;
          const {actualBoundingBoxAscent: up, actualBoundingBoxDescent: down} = canvas.measureText('0123456789dhms%');
          for (const width of [550, 218]) for (const row of rows) {
            const complain = (...what) => wrong.push([row.querySelector('.name').innerText.trim(), width, ...what]);
            row.querySelector('.row-meter').style.width = width + 'px';
            const track = row.querySelector('.clip'), fill = row.querySelector('.fill');
            const bar = track.getBoundingClientRect(), edge = fill.getBoundingClientRect().right;
            const lost = getComputedStyle(track, '::before'), hatched = bar.right - parseFloat(lost.width);
            const bare = getComputedStyle(track).backgroundColor, due = row.querySelector('.due');
            // An element as wide as a calculated length measures it.
            const size = (css, parent) => {
              const probe = parent.appendChild(document.createElement('div'));
              probe.style.cssText = `position:absolute;width:${css}`;
              const {width} = probe.getBoundingClientRect();
              probe.remove();
              return width;
            };
            const [pct, clock] = ['.pct', '.reset'].map(s => {
              const label = row.querySelector('.row-meter ' + s), box = label.getBoundingClientRect();
              const text = document.createRange();
              text.selectNodeContents(label);
              const words = text.getBoundingClientRect(), style = getComputedStyle(label);
              if (style.color !== 'rgba(0, 0, 0, 0)' || style.webkitBackgroundClip !== 'text') complain(s, 'has another color');
              const [, on, stop, off] = style.backgroundImage.match(/^linear-gradient\(90deg, (\w+\([^)]*\)) (.+), (\w+\([^)]*\)) 0px\)$/);
              const turn = box.left + Math.min(size(stop, label), box.width), end = Math.max(box.left, Math.min(edge, box.right));
              if (Math.abs(turn - end) > .6) complain(s, 'turns at', turn, end);
              if (words.left < turn && contrast([on], [getComputedStyle(fill).backgroundColor]) < 4.5) complain(s, 'contrast on the fill');
              const under = [[bare], ...(due ? [[bare, getComputedStyle(due).backgroundColor]] : []),
                             ...(words.right > hatched ? colors(lost.backgroundImage).map(c => [bare, lost.backgroundColor, c]) : [])];
              if (words.right > turn && Math.min(...under.map(layers => contrast([off], layers))) < 4.5) complain(s, 'contrast beside the fill');
              return words;
            });
            for (const gap of [pct.left - bar.left, bar.right - clock.right]) if (gap < 3 || gap > 9) complain('gap', gap);
            if (clock.left - pct.right < 6) complain('touching');
            row.scrollIntoView({block: 'center'});
            const {top} = track.getBoundingClientRect(), probe = row.querySelector('.reset').appendChild(document.createElement('span'));
            probe.style.display = 'inline-block';
            const baseline = probe.getBoundingClientRect().bottom - top, [first, last] = [baseline - up, baseline + down];
            probe.remove();
            if (first < 6 || last > 18) complain('the characters are at', first, last);
            for (const mark of row.querySelectorAll('.now, .ghost, .fable-limit')) {
              // A mark like this one, moved along the bar.
              const moved = mark.parentElement.appendChild(document.createElement('div')), ends = getComputedStyle(mark);
              for (const [x, whole] of [[pct.left, false], [pct.right, false], [pct.right + 8, true],
                                        [clock.left - 8, true], [clock.left, false], [clock.right, false]]) {
                moved.style.cssText = `position:absolute;inset:${ends.top} auto ${ends.bottom} ${x - bar.left - 1}px;width:2px;pointer-events:auto`;
                const shows = [-2, 1, first - 3, first - 1, 12, last + 1, last + 3, 23, 26]
                  .map(y => document.elementsFromPoint(x, top + y).includes(moved));
                if (shows.join() !== [true, true, true, whole, whole, whole, true, true, true].join()) complain('a mark at', x, whole, shows);
              }
              moved.remove();
            }
          }
          return [rows.length, wrong];
        """)
        self.assertEqual([count, wrong], [17, []])

    def test_page_uses_the_window(self):
        """Replicata: open the dashboard with ten bars in a window 1280 × 1220 pixels in size, open two graphs, and make the
        window narrower and wider.
        Expectata: everything fits without scrolling, the graph of waste at the foot too. Each closed row takes at most 44 pixels,
        with its name, its signs and its bar beside each other. All bars start and end at the same places, and take more than half
        of the window. The five hours are above the right end of the bar, a thin bar that ends where the large one does. The signs
        that sort by either countdown are above the ends of these countdowns. That's still so when the window is 960 pixels wide,
        half of a common screen. On a phone the large bar is as wide as the row, each kind of sign has a column of its own, and a row
        takes at most 72 pixels, so that every name is on one line. Nothing sticks out sideways at any width, and on anything wider than a
        phone the labels on a large bar leave more than half of it free for the ticks.
        Resultata if red: the page wastes the window, so the graphs push each other out of sight, or the ticks are behind the
        labels."""
        week = quals.OutputQuals.codex_week
        cards = [guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW), guts.Card("Claude Team", guts.parse_claude(quals.TEAM_FIXTURE)[0], NOW),
                 guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW), week("OpenAI Codex", 35), week("Codex Team", 38),
                 guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW), guts.Card("Claude Duet", [guts.Window("credit", 43.9, None)], NOW)]
        today = int(NOW.timestamp() // 86400)
        waste = {c.service: {w.name: {today - 5: 0.1, today: 0.2} for w in c.windows if not w.burst} for c in cards[:-1]}
        wide, middle, narrow, height, spill, crowded = inspect_window(guts.html_page(cards, at=NOW, waste=waste), """
          const box = e => e.getBoundingClientRect(), all = s => [...doc.querySelectorAll('.row ' + s)].map(box);
          const edges = boxes => [...new Set(boxes.map(b => [b.left, b.right].map(Math.round).join()))];
          const facts = width => {
            at(width, 1220);
            const bars = all('.row-meter'), bursts = all('.burst i'), heads = all('.row-head');
            return {rows: [...doc.querySelectorAll('.row')].map(row => box(row).height), share: bars[0].width / width,
                    edges: [edges(bars), edges(bursts)],
                    signs: ['.reset-credit', '.row-head .switch'].map(s => new Set(all(s).map(b => Math.round(b.left))).size),
                    sorts: [['reset', bars], ['burst', all('.burst time')]].map(([key, [{right}]]) =>
                      right - box(doc.querySelector(`[data-sort=${key}] svg`)).right),
                    line: bars.every((b, i) => heads[i].right <= b.left),
                    above: bars.every((b, i) => bursts[i].bottom <= b.top && Math.abs(bursts[i].right - b.right) < 1)};
          };
          const wide = facts(1280), middle = facts(960), narrow = facts(390), spill = [], crowded = [];
          for (let width = 320; width <= 1720; width += 10) {
            at(width, 1220);
            if (doc.documentElement.scrollWidth > width) spill.push(width);
            const [bar, ...labels] = ['.row-meter', '.pct', '.reset'].map(s => Math.max(...all(s).map(b => b.width)));
            if (width > 450 && labels[0] + labels[1] >= bar / 2) crowded.push([width, labels, bar]);
          }
          at(1280, 1220);
          for (const i of [0, 8]) doc.querySelectorAll('.row details.trend')[i].open = true;
          return [wide, middle, narrow, doc.documentElement.scrollHeight, spill, crowded];
        """)
        self.assertEqual((len(wide["rows"]), wide["line"], middle["line"]), (10, True, True))
        self.assertEqual([size["above"] for size in (wide, middle, narrow)], [True] * 3)
        self.assertLessEqual(max(wide["rows"] + middle["rows"]), 44)
        self.assertLessEqual(max(narrow["rows"]), 72)
        self.assertEqual(wide["signs"] + narrow["signs"], [1, 1, 1, 1])
        for gap in wide["sorts"] + middle["sorts"] + narrow["sorts"]:
            self.assertTrue(0 <= gap <= 12, gap)
        self.assertGreater(wide["share"], 0.5)
        self.assertGreater(narrow["share"], 0.75)
        self.assertEqual([len(e) for e in (*wide["edges"], *narrow["edges"])], [1, 1, 1, 1])
        self.assertLessEqual(height, 1220)
        self.assertEqual((spill, crowded), ([], []))

    def test_names_break_only_between_words(self):
        """Replicata: open the dashboard on phones of all widths, with a bar of every kind and some extra usage.
        Expectata: a name can take several lines, but each of its words is in one piece.
        Resultata if red: "Antigravity" ends with a single letter on a line of its own."""
        cards = [guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW, benefits=guts.Benefits(extra="$27.75", cap=" / $100")),
                 guts.Card("Claude Team", guts.parse_claude(quals.TEAM_FIXTURE)[0], NOW), quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW),
                 guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)]
        words, broken = inspect_window(guts.html_page(cards, at=NOW), r"""
          const broken = [];
          let words = 0;
          for (let width = 320; width <= 430; width++) {
            at(width, 1220);
            for (const name of doc.querySelectorAll('.row .name')) {
              const texts = doc.createTreeWalker(name, NodeFilter.SHOW_TEXT);
              while (texts.nextNode()) for (const {0: word, index} of texts.currentNode.data.matchAll(/\S+/g)) {
                const piece = doc.createRange();
                piece.setStart(texts.currentNode, index);
                piece.setEnd(texts.currentNode, index + word.length);
                if (new Set(Array.from(piece.getClientRects(), box => box.top)).size > 1) broken.push([width, word]);
                words++;
              }
            }
          }
          return [words, broken];
        """)
        self.assertGreater(words, 1000)
        self.assertEqual(broken, [])

    def test_tab_goes_from_left_to_right(self):
        """Replicata: open the dashboard in a wide window and press Tab again and again.
        Expectata: it goes along the signs above the rows, and then along each row, from one right end to the next.
        Resultata if red: the frame around the control that has the focus jumps back and forth."""
        card = guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW - dt.timedelta(minutes=1))
        lines = inspect_window(guts.html_page([card], at=NOW), """
          at(1280, 800);
          doc.querySelectorAll('button').forEach(b => b.disabled = false);
          return Array.from(doc.querySelectorAll('.sort, .row'), line => Array.from(
            line.querySelectorAll('button, [tabindex="0"]')).filter(stop => stop.checkVisibility())
            .map(stop => Math.round(stop.getBoundingClientRect().right)));
        """)
        self.assertGreaterEqual(min(map(len, lines)), 4)
        for line in lines:
            self.assertEqual(line, sorted(line))

    def test_five_hours_of_a_signed_out_account_are_gray(self):
        """Replicata: Claude has used some of its five hours. Then its login runs out.
        Expectata: the small bar is as gray and as faint as the name in its row.
        Resultata if red: a bar in full color, with a running countdown, looks like quota that can be used now."""
        read = guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW)
        out = guts.merged(read, guts.Card("Claude plan", [], NOW, error="401", sign_in="claude auth login"))
        for row in inspect_page([out], """
          return Array.from(document.querySelectorAll('.row'), row => ['.row-head', '.burst i', '.burst time'].map(s => {
            const {filter, opacity} = getComputedStyle(row.querySelector(s));
            return [filter, Number(opacity)];
          }));
        """):
            self.assertEqual(row, [row[0]] * 3)
            self.assertEqual(row[1][0], "grayscale(1)")
            self.assertLess(row[1][1], 1)

    def test_only_the_bar_of_a_failed_row_has_a_dashed_frame(self):
        """Replicata: both Codex weeks are 97% used. The personal account can't be read any more, the Team account can. Open the
        dashboard, first as usual, and then with a high-contrast theme on, which replaces all colors by a few.
        Expectata: Codex's bar has a dashed frame, both times, which neither the fill nor the five hours cover. Team Codex's never
        has.
        Resultata if red: an old reading looks like one that was just made."""
        read = quals.OutputQuals.codex_week("Codex Team", 97)
        page = guts.html_page([dataclasses.replace(read, service="OpenAI Codex", error="HTTP 500"), read], at=NOW)
        for theme in ([], [quals.HIGH_CONTRAST]):
            with self.subTest(theme):
                self.assertEqual(inspect_window(page, """
                  return [1280, 390].map(width => {
                    at(width, 800);
                    return Object.fromEntries(Array.from(doc.querySelectorAll('.row'), row => {
                      // A fill is inside its bar's border, but over the outline if that has a negative offset.
                      const bar = row.querySelector('.clip'), {borderTopStyle, outlineStyle, outlineOffset, outlineWidth} = view.getComputedStyle(bar);
                      const [offset, line] = [outlineOffset, outlineWidth].map(parseFloat);
                      const room = bar.getBoundingClientRect().top - row.querySelector('.burst').getBoundingClientRect().bottom;
                      return [row.querySelector('.name').innerText.trim(),
                              borderTopStyle === 'dashed' || outlineStyle === 'dashed' && offset >= 0 && offset + line <= room];
                    }));
                  });
                """, *theme), [{"Codex": True, "Team Codex": False}] * 2)

    def test_hatching_has_the_color_of_a_high_contrast_theme(self):
        """Replicata: Team's week is 75.2% used, with Fable at 40% of its limit. Look at its two bars, first as usual, and then
        with a high-contrast theme on, which replaces all colors by a few.
        Expectata: as usual, each bar's hatching has the other one's color. With the theme, both have the theme's.
        Resultata if red: on a theme's black, the hatching of one bar is dark orange and hard to see."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude Team", 75.2, 40)], at=NOW)
        usual, themed = ({*inspect_window(page, """
          return Array.from(doc.querySelectorAll('.row .clip'), track => view.getComputedStyle(track, '::before').backgroundImage);
        """, *theme)} for theme in ([], [quals.HIGH_CONTRAST]))
        self.assertEqual((len(usual), len(themed)), (2, 1))
        self.assertTrue(usual.isdisjoint(themed))

    def test_high_contrast_theme_fades_no_words(self):
        """Replicata: Claude's week is used up. Team's login has ended. Codex has no five-hour limit. Turn a high-contrast theme on.
        Expectata: all words and numbers in the rows are at full strength.
        Resultata if red: the name of the account that waits for a login is hard to read for someone who needs such a theme."""
        windows = [guts.Window("five_hour", 41, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True),
                   guts.Window("seven_day", 100, NOW + dt.timedelta(hours=36), 7 * 86400)]
        cards = [guts.Card("Claude plan", windows, NOW), quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 guts.Card("Claude Team", windows, NOW, error="401", sign_in="claude auth login")]
        full, faded = inspect_window(guts.html_page(cards, at=NOW), """
          at(1280, 800);
          const words = Array.from(doc.querySelectorAll('.row *')).filter(
            e => e.checkVisibility() && Array.from(e.childNodes).some(n => n.nodeType === 3 && n.data.trim()));
          const strength = e => e ? view.getComputedStyle(e).opacity * strength(e.parentElement) : 1;
          return [true, false].map(full => words.filter(e => (strength(e) === 1) === full).map(e => e.outerHTML));
        """, quals.HIGH_CONTRAST)
        self.assertGreater(len(full), 12)
        self.assertEqual(faded, [])

    def test_dots_show_in_a_high_contrast_theme(self):
        """Replicata: Claude and Codex have each lost quota, and Codex is signed in to Team. Turn on a high-contrast theme, which
        replaces all colors by a few. Look at the list beside the graph of waste. Then put the mouse on the name of each row.
        Expectata: in the list, each account's dot has the same color as without the theme. On a name, the three dots of the handle
        contrast with what is behind them.
        Resultata if red: nobody can tell whose waste is whose, or nothing shows that a row can be dragged."""
        cards = [quals.OutputQuals.claude_card("Claude plan", 75, 40), quals.OutputQuals.codex_week("Codex Team", 35)]
        waste = {card.service: {card.windows[0].name: {int(NOW.timestamp() // 86400): 1.0}} for card in cards}
        page = guts.html_page(cards, at=NOW, active={"Codex Team"}, waste=waste).replace(":hover", ".hovered")
        (usual, _), (themed, handles) = (inspect_window(page, CONTRAST + """
          const look = element => view.getComputedStyle(element);
          const list = Array.from(doc.querySelectorAll('.waste .dot'), dot => look(dot).backgroundColor);
          return [list, Array.from(doc.querySelectorAll('.name'), name => {
            name.classList.add('hovered');
            // The upper and the lower dot are shadows of the one in the middle.
            const {visibility, backgroundColor, boxShadow} = look(name.querySelector('.dot'));
            const behind = [doc.body, name].map(element => look(element).backgroundColor);
            return [visibility, [backgroundColor, ...colors(boxShadow)].map(dot => contrast([...behind, dot], behind))];
          })];
        """, *theme) for theme in ([], [quals.HIGH_CONTRAST]))
        self.assertEqual(len(set(usual)), 2)
        self.assertEqual(themed, usual)
        self.assertEqual([(visibility, len(contrasts)) for visibility, contrasts in handles], [("visible", 3)] * 3)
        self.assertGreaterEqual(min(min(contrasts) for _, contrasts in handles), 3)

    def test_tick_of_a_fresh_reading_has_clean_edges(self):
        """Replicata: open the dashboard in a window 1280 pixels wide. Look at a bar fifteen minutes after its reading.
        Expectata: the translucent tick, a pixel further on, doesn't stick out beside the solid one.
        Resultata if red: some ticks have a pale seam on their right side, and others don't."""
        solid, translucent = inspect_window(guts.html_page([quals.OutputQuals.codex_week("OpenAI Codex", 90)], at=NOW), REACH + """
          at(1280, 800, 900);
          return ['.now', '.ghost'].map(s => reach(doc.querySelector(s)));
        """)
        self.assertNotEqual(sum(solid[::2]) / 2, sum(translucent[::2]) / 2)
        self.assertLessEqual(solid[0], translucent[0])
        self.assertLessEqual(translucent[2], solid[2])

    def test_both_ticks_show_while_a_reading_is_fresh(self):
        """Replicata: open the dashboard right after a reading, when both ticks are at the same place. Then point at the ends of
        the ticks, above and below the bar.
        Expectata: the translucent tick sticks out beyond the solid one at both ends, where its tooltip opens.
        Resultata if red: the time that it is now can't be told from that of the reading until one tick has left the other."""
        solid, translucent, hit = inspect_window(guts.html_page([quals.OutputQuals.codex_week("OpenAI Codex", 90)], at=NOW), REACH + """
          at(1280, 800);
          const [solid, ghost] = ['.now', '.ghost'].map(s => doc.querySelector(s)), [left, top, right, bottom] = reach(ghost);
          return [reach(solid), reach(ghost), [top + 1, bottom - 1].map(y => doc.elementFromPoint((left + right) / 2, y) === ghost)];
        """)
        self.assertAlmostEqual(sum(solid[::2]) / 2, sum(translucent[::2]) / 2, places=1)
        self.assertGreaterEqual(min(solid[1] - translucent[1], translucent[3] - solid[3]), 1.5)
        self.assertEqual(hit, [True, True])

    def test_used_up_week_is_what_its_row_waits_for(self):
        """Replicata: Claude's week is used up, with a day and a half to go. Its five hours are at 41%, with an hour to go. Team's are
        used up as well as its week. Look at both rows in light and in dark mode.
        Expectata: their thin bars are as gray as the large ones, and the countdowns beside these look the same on both rows. The one
        to the end of the week is easier to read.
        Resultata if red: the only color and the clearest digits on a row say that the account is back in an hour."""
        cards = [guts.Card(service, [guts.Window("five_hour", used, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True),
                                     guts.Window("seven_day", 100, NOW + dt.timedelta(hours=36), 7 * 86400)], NOW)
                 for service, used in (("Claude plan", 41), ("Claude Team", 100))]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              const page = getComputedStyle(document.body).backgroundColor;
              return [...document.querySelectorAll('.row')].map(row => {
                const style = s => getComputedStyle(row.querySelector(s)), small = style('.burst time');
                const long = colors(style('.reset').backgroundImage)[0];
                // What is fainter is seen as if through a veil of the page's color.
                const veil = `color-mix(in srgb, ${page} ${100 - 100 * small.opacity}%, transparent)`;
                return {gray: ['.burst i', '.row-meter'].map(s => style(s).filter), digits: [small.color, small.fontWeight],
                        small: contrast([page, small.color, veil], [page]),
                        large: contrast([long], [style('.fill').backgroundColor])};
              });
            """):
            self.assertEqual(len(theme), 2)
            self.assertEqual(*(row["digits"] for row in theme))
            for row in theme:
                self.assertEqual(row["gray"], ["grayscale(1)"] * 2)
                self.assertGreater(row["large"], row["small"])

    def test_aleph_goes_and_comes_with_the_server(self):
        """Replicata: open the dashboard. Its server is gone for a few seconds. Then another program has its port for a while. Later the
        dashboard's server takes requests, but doesn't answer any more, not even a click on a refresh icon.
        Expectata: each time, the word in the header, the one on a golem's forehead, loses its first letter within seconds, which makes
        "dead" of "truth". The first two times the letter comes back, and that is all. The last time the other two letters turn red.
        Resultata if red: the page counts on as if nothing had happened, or a short pause looks like the end."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          const servers = {
            up: async () => new Response(""" + json.dumps(guts.edition()) + """),
            gone: async () => { throw new TypeError("no server"); },
            taken: async () => new Response("what?", {status: 404}),
            silent: (_, {signal} = {}) => new Promise((_, reject) => signal?.addEventListener("abort", () => reject(signal.reason))),
          };
          window.fetch = servers.up;
          const word = document.querySelector(".emet"), look = part => getComputedStyle(word, part), quiet = look("::after").color, seen = [];
          for (const [second, server, later] of [[3, "gone", 3], [10, "up", 3], [17, "taken", 3], [24, "up", 3], [31, "silent", 60]]) {
            setTimeout(() => { window.fetch = servers[server]; }, 1000 * second);
            // The page has noticed. Chrome's virtual time moves no transition, so this does.
            setTimeout(() => {
              word.getAnimations({subtree: true}).forEach(change => { change.currentTime = 1000 * later; });
              seen.push([Number(look("::before").opacity), Number(look("::after").opacity), look("::after").color === quiet]);
            }, 1000 * second + 6900);
          }
          setTimeout(() => document.querySelector("[data-refresh]").click(), 31100);
          setTimeout(() => document.body.dataset.seen = JSON.stringify(seen), 38000);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 39)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])),
                         [[0, 1, True], [1, 1, True], [0, 1, True], [1, 1, True], [0, 1, False]])

    def test_aleph_stays_while_many_readings_take_long(self):
        """Replicata: open the dashboard. When the next poll is due, click on the refresh icons of five accounts. Every reading takes half
        a minute.
        Expectata: the server answers everything else at once, so the word in the header keeps its first letter.
        Resultata if red: the word says "dead". A browser sends a server at most six requests at once, and holds back the one that asks
        whether it is there."""
        week = lambda quota: guts.Window(quota, 35, NOW + dt.timedelta(days=2), 7 * 86400)
        cards = [guts.Card(service, [week(quota)], NOW) for service, quota in (
            ("OpenAI Codex", "168h"), ("Codex Team", "168h"), ("Claude plan", "seven_day"), ("Claude Team", "seven_day"),
            ("GitHub Copilot", "premium_interactions"))]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
          let readings = 0;
          window.fetch = (path, {signal} = {}) => new Promise((done, fail) => {
            signal?.addEventListener("abort", () => fail(signal.reason));
            if (path !== "/revision") document.body.dataset.readings = ++readings;
            else if (readings < 6) done(new Response(""" + json.dumps(guts.edition()) + """));
          });
          const then = Date.now();
          Date.now = () => then + """ + str(1000 * guts.POLL_S) + """;
          setTimeout(() => document.querySelectorAll("[data-refresh]").forEach(icon => icon.click()), 1500);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 15)
        self.assertIn('data-readings="6"', dom)
        self.assertIn('class="emet"', dom)

    def test_aleph_goes_while_three_readings_hang(self):
        """Replicata: set prefer_fable to true, so that each Claude account has two rows. Open the dashboard with both and Codex. Click on
        the refresh icons of the three. The server takes the requests, but doesn't answer any more.
        Expectata: the word in the header says "dead" within seconds.
        Resultata if red: it says "truth" for as long as the icons turn, because the page has stopped asking."""
        cards = [self.READ, *(quals.OutputQuals.claude_card(service, 20, 20) for service in ("Claude plan", "Claude Team"))]
        page = guts.html_page(cards, at=NOW)
        self.assertEqual(page.count('data-refresh="'), 5)
        page = page.replace("</script>", """
          let readings = 0;
          window.fetch = (path, {signal} = {}) => new Promise((_, fail) => {
            signal?.addEventListener("abort", () => fail(signal.reason));
            if (path !== "/revision") document.body.dataset.readings = ++readings;
          });
          // A click turns off the other icon of the same account.
          document.querySelectorAll("[data-refresh]").forEach(icon => icon.click());
        </script>""")
        _, dom = quals.browser_session(page, NOW, 9)
        self.assertIn('data-readings="3"', dom)
        self.assertIn('class="emet is-dead"', dom)

    def test_server_that_reports_a_failure_is_alive(self):
        """Replicata: make history.sqlite read-only, so that the server can't store a reading. Click on the refresh icon of Codex.
        Expectata: the icon says what went wrong. The word in the header keeps its first letter.
        Resultata if red: the word says "dead" until the page's next check, although the server has just answered."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          // The page's own check stays without an answer: on a busy machine it can come before the look.
          window.fetch = async path => path === "/revision" ? new Promise(() => {}) : new Response("readonly database", {status: 500});
          document.querySelector("[data-refresh]").click();
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn('data-tip="readonly database"', dom)
        self.assertIn('class="emet"', dom)

    def test_answer_that_breaks_off_is_a_failure(self):
        """Replicata: make history.sqlite read-only, so that the server can't store a reading. Click on a refresh icon. The server is
        stopped while it says what went wrong. A little later it is back, but none of its answers gets through to the end.
        Expectata: the icon can be clicked again and says that something went wrong. The word in the header says "dead".
        Resultata if red: the icon turns for good, and the page neither polls nor reloads any more."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          const half = () => new ReadableStream({start: answer => answer.error(new TypeError())});
          window.fetch = async (_, {method} = {}) => new Response(half(), {status: method ? 500 : 200});
          document.querySelector("[data-refresh]").click();
        </script>""")
        _, dom = quals.browser_session(page, NOW, 4)
        [icon] = re.findall("<button[^>]*data-refresh=[^>]*>", dom)
        self.assertIn("TypeError", icon)
        self.assertNotIn("disabled", icon)
        self.assertIn('class="emet is-dead"', dom)

    def test_aleph_is_at_the_right_end_of_its_word(self):
        """Replicata: open the dashboard. Look at the word in the header.
        Expectata: its first letter, the one that can go away, is at the right, where a Hebrew word begins.
        Resultata if red: the letters say neither "truth" nor "dead"."""
        page = guts.html_page([self.READ], at=NOW).replace(
            "</head>", "<style>.emet { pointer-events: none; } .emet::before { pointer-events: auto; }</style></head>")
        left, right, aleph = inspect_window(page, """
          at(1280, 800);
          const word = doc.querySelector('.emet'), {left, right, top, bottom} = word.getBoundingClientRect(), aleph = [];
          for (let x = left + .5; x < right; x++) if (doc.elementFromPoint(x, (top + bottom) / 2) === word) aleph.push(x);
          return [left, right, aleph];
        """)
        self.assertTrue(aleph)
        self.assertGreater(min(aleph), (left + right) / 2)

    def test_page_that_asks_no_server_doesnt_say_truth(self):
        """Replicata: open the public page. Save the dashboard, and open the file. Then stop the server of each.
        Expectata: these pages never ask a server. So the public one has no word in the header, and the one in the file says "dead".
        Resultata if red: it says "truth" for as long as it is open, whatever has become of the server."""
        public, own = (guts.html_page([self.READ], at=NOW, public_url=url) for url in ("https://example.org/", None))
        self.assertNotIn('class="emet', public)
        self.assertIn('class="emet is-dead"', quals.browser_dom(own, NOW))

    def test_reload_waits_for_a_server_that_answers(self):
        """Replicata: open the Advanced settings and tick a box. Save guts.py, and stop the server a few seconds later. Then close the
        settings, click on a refresh icon, and wait until the next poll is due. After some more seconds start the server again.
        Expectata: the page reloads once the server is back.
        Resultata if red: it reloads before, so the browser's error page takes the place of the last readings."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          if (history.state?.server) document.body.dataset.server = history.state.server;  // As it was at the reload.
          else {
            const answers = async () => new Response("newer"), fails = async () => { throw new TypeError("no server"); };
            const section = document.querySelector(".settings");
            section.open = true;
            section.querySelector("[name=prefer_fable]").click();
            for (const [second, server, fetch] of [[0, "newer", answers], [5, "gone", fails], [15, "back", answers]])
              setTimeout(() => { window.fetch = fetch; history.replaceState({...history.state, server}, ""); }, 1000 * second);
            setTimeout(() => { section.open = false; }, 8000);
            setTimeout(() => document.querySelector("[data-refresh]").click(), 10000);
            setTimeout(() => { const then = Date.now(); Date.now = () => then + """ + str(1000 * guts.POLL_S) + """; }, 12000);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 22)
        self.assertEqual(re.findall('data-server="(.*?)"', dom), ["back"])

    def test_request_that_dies_with_the_server_reloads_nothing(self):
        """Replicata: click on a refresh icon. While the reading takes its time, save guts.py, and then stop the server. After some seconds
        start it again.
        Expectata: the page reloads once the server is back.
        Resultata if red: it reloads as soon as the request has failed, so the browser's error page takes the place of the last readings."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          if (history.state?.server) document.body.dataset.server = history.state.server;  // As it was at the reload.
          else {
            let stop;
            const newer = async () => new Response("newer"), fails = async () => { throw new TypeError("no server"); };
            const reads = path => path === "/revision" ? newer() : new Promise((_, fail) => { stop = fail; });
            for (const [second, server, fetch] of [[0, "newer", reads], [5, "gone", fails], [10, "back", newer]])
              setTimeout(() => { window.fetch = fetch; history.replaceState({...history.state, server}, ""); }, 1000 * second);
            setTimeout(() => document.querySelector("[data-refresh]").click(), 1000);
            setTimeout(() => stop(new TypeError("no server")), 5100);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 15)
        self.assertEqual(re.findall('data-server="(.*?)"', dom), ["back"])

    def test_reading_that_arrives_during_a_check_counts(self):
        """Replicata: open the Advanced settings and tick a box. Click a refresh icon just after the page has asked whether there is newer
        code. The reading is there before the whole answer to that. Then close the settings without saving.
        Expectata: within seconds the page reloads, and has the reading.
        Resultata if red: the refresh icon turns until the next poll."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          const loads = 1 + (history.state?.loads ?? 0);
          history.replaceState({...history.state, loads}, "");
          document.body.dataset.loads = loads;
          if (loads === 1) {
            // The first check is at two seconds.
            const slowly = () => new Promise(done => setTimeout(done, 1000, """ + json.dumps(guts.edition()) + """));
            window.fetch = async path => path === "/revision" ? {ok: true, text: slowly} : new Response(null, {status: 204});
            const section = document.querySelector(".settings");
            section.open = true;
            section.querySelector("[name=prefer_fable]").click();
            setTimeout(() => document.querySelector("[data-refresh]").click(), 2500);
            setTimeout(() => { section.open = false; }, 5000);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 10)
        self.assertIn('data-loads="2"', dom)

    def test_page_that_the_browser_has_saved_goes_on(self):
        """Replicata: save the open dashboard as "Webpage, Complete", for which the browser writes down what the page is made of at that
        moment. Open the file an hour later.
        Expectata: the reading is an hour old. Resultata if red: its age stands still, as does all that a script moves."""
        now, later = inspect_window(guts.html_page([self.READ], at=NOW), """
          const age = () => doc.querySelector('.age').textContent, now = age(), saved = doc.documentElement.outerHTML;
          doc.open();
          at(1280, 800, 3600);
          doc.write(saved);
          doc.close();
          return [now, age()];
        """)
        self.assertEqual(now, "0s")
        self.assertTrue(later.startswith("1h"), later)

    def test_gray_bar_has_no_part_that_looks_left(self):
        """Replicata: Codex can be used, and its five hours haven't begun. Team Codex and Team have used up theirs, with half of the
        week left, and Team can't be read any more. Claude's week is used up. Copilot has no five-hour limit. Look at the bars in light
        and in dark mode.
        Expectata: what Team Codex and Team have left of the week is easy to tell from what Codex has left, and Copilot's thin bar from
        Codex's. The fill of Team Codex, which comes back within the hour, stands out from the page more than Claude's.
        Resultata if red: quota that can't be used looks like quota that can, or like quota that is gone."""
        hour, day = dt.timedelta(hours=1), dt.timedelta(days=1)
        waits = lambda service, short, long: guts.Card(
            service, [guts.Window(short, 100, NOW + hour, 5 * 3600, burst=True), guts.Window(long, 50, NOW + 5 * day, 7 * 86400)], NOW, allowed=False)
        cards = [guts.Card("OpenAI Codex", [guts.Window("5h", 0, None, 5 * 3600, burst=True), guts.Window("168h", 50, NOW + 5 * day, 7 * 86400)], NOW),
                 waits("Codex Team", "5h", "168h"), dataclasses.replace(waits("Claude Team", "five_hour", "seven_day"), error="HTTP 500"),
                 guts.Card("Claude plan", [guts.Window("seven_day", 100, NOW + day, 7 * 86400)], NOW),
                 guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 50, NOW + 9 * day, 31 * 86400)], NOW)]
        for *different, waiting, used_up in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              const rows = Object.fromEntries(Array.from(document.querySelectorAll('.row'), row => [row.querySelector('.name').textContent, row]));
              const page = getComputedStyle(document.body).backgroundColor;
              const strength = e => e ? getComputedStyle(e).opacity * strength(e.parentElement) : 1;
              const looks = (name, part) => {
                const e = rows[name].querySelector(part);
                return [page, getComputedStyle(e).backgroundColor, `color-mix(in srgb, ${page} ${100 - 100 * strength(e)}%, transparent)`];
              };
              return [contrast(looks('Team Codex', '.clip'), looks('Codex', '.clip')), contrast(looks('Team', '.clip'), looks('Codex', '.clip')),
                      contrast(looks('Copilot', '.burst i'), looks('Codex', '.burst i')),
                      contrast([page], looks('Team Codex', '.fill')), contrast([page], looks('Claude', '.fill'))];
            """):
            self.assertGreaterEqual(min(different), 1.3, different)
            self.assertGreater(waiting, 1.2 * used_up)

    def test_frame_of_a_failed_bar_is_apart_from_its_fill(self):
        """Replicata: 97% of every quota is used, and none of the accounts can be read any more. Look at the bars in light and in dark
        mode.
        Expectata: between the dashed frame and the fill is a line that contrasts with both, whatever the fill's color.
        Resultata if red: the red dashes are lost along an orange or a pink fill, so an old reading looks like one that was just made."""
        cards = [guts.Card(service, [guts.Window(quota, 97, NOW + dt.timedelta(days=2), 7 * 86400) for owner, quota in guts.BAR_META
                                     if owner == service], NOW, error="HTTP 500") for service in dict.fromkeys(service for service, _ in guts.BAR_META)]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              const page = getComputedStyle(document.body).backgroundColor;
              return Array.from(document.querySelectorAll('.row'), row => {
                const [bar, fill] = ['.clip', '.fill'].map(s => getComputedStyle(row.querySelector(s)));
                const inside = colors(getComputedStyle(row.querySelector('.row-meter'), '::after').boxShadow);
                // Beside the frame is the page, or a line that is drawn over the end of the fill.
                const [line = fill.backgroundColor] = parseFloat(bar.outlineOffset) > 0 ? [page] : inside;
                return [contrast([page, bar.outlineColor], [line]), contrast([line], [fill.backgroundColor])];
              });
            """):
            self.assertEqual(len(theme), len(guts.BAR_META))
            self.assertGreaterEqual(min(map(min, theme)), 2, theme)

    def test_countdown_is_quiet_once_the_wait_is_over(self):
        """Replicata: Codex has used some of its five hours, Team Codex all of them. Team's are over in a minute. Leave the page open for
        two minutes, without a new reading.
        Expectata: at first Team's countdown stands out. Once its row has its color back, the countdown looks like that of Codex.
        Resultata if red: the boldest digits on the page belong to a wait that is over."""
        cards = [guts.Card(service, [guts.Window("5h", used, NOW + dt.timedelta(minutes=1), 5 * 3600, burst=True),
                                     guts.Window("168h", 40, NOW + dt.timedelta(days=3), 7 * 86400)], NOW, allowed=used < 100)
                 for service, used in (("OpenAI Codex", 40), ("Codex Team", 100))]
        before, after = inspect_window(guts.html_page(cards, at=NOW), """
          return [0, 120].map(seconds => {
            at(1280, 800, seconds);
            return Array.from(doc.querySelectorAll('.burst'), burst => {
              const {color, fontWeight} = view.getComputedStyle(burst);
              return [color, fontWeight];
            });
          });
        """)
        self.assertNotEqual(*before)
        self.assertEqual(*after)

    def test_colors_differ_for_every_eye(self):
        """Replicata: open the dashboard with a bar of each color, in light and in dark mode. Look at them with eyes that see all
        colors, and with eyes that lack the cones for red, or for green, as those of 1 man in 50 do.
        Expectata: no two colors look alike.
        Resultata if red: for some eyes two models have the same bar."""
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 40), quals.OutputQuals.claude_card("Claude Team", 60, 40),
                 guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW), guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 9, NOW + dt.timedelta(days=9), 31 * 86400)], NOW),
                 guts.Card("Claude Duet", [guts.Window("credit", 40, None)], NOW)]
        # On linear RGB: Machado, Oliveira and Fernandes (2009), https://www.inf.ufrgs.br/~oliveira/pubs_files/CVD_Simulation/CVD_Simulation.html
        eyes = {"all": ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
                "no red": ((0.152286, 1.052583, -0.204868), (0.114503, 0.786281, 0.099216), (-0.003882, -0.048116, 1.051998)),
                "no green": ((0.367322, 0.860646, -0.227968), (0.280085, 0.672501, 0.047413), (-0.011820, 0.042940, 0.968881))}
        # https://bottosson.github.io/posts/oklab/
        cones = ((0.4122214708, 0.5363325363, 0.0514459929), (0.2119034982, 0.6806995451, 0.1073969566), (0.0883024619, 0.2817188376, 0.6299787005))
        oklab = ((0.2104542553, 0.7936177850, -0.0040720468), (1.9779984951, -2.4285922050, 0.4505937099), (0.0259040371, 0.7827717662, -0.8086757660))
        turn = lambda matrix, vector: [sum(a * b for a, b in zip(row, vector, strict=True)) for row in matrix]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              return [...new Set(Array.from(document.querySelectorAll('.row .fill'), fill => getComputedStyle(fill).backgroundColor))].map(color => {
                luminance([color]);
                return [...canvas.getImageData(0, 0, 1, 1).data].slice(0, 3);
              });
            """):
            self.assertEqual(len(theme), 7)
            for name, eye in eyes.items():
                seen = [turn(oklab, [max(0, v) ** (1 / 3) for v in turn(cones, turn(eye, [
                    v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4 for v in (c / 255 for c in color)]))]) for color in theme]
                with self.subTest(name, theme=theme):
                    self.assertGreaterEqual(min(math.dist(a, b) for a, b in itertools.combinations(seen, 2)), 0.05)

    def test_what_waits_to_be_used_is_no_empty_part(self):
        """Replicata: nine tenths of each weekly quota are left halfway through its week. Team Codex can't be used for the next hour.
        Look at the bars in light and in dark mode.
        Expectata: the pale stretch between the fill and the tick is easy to tell from the empty part behind the tick, and from the
        fill.
        Resultata if red: only the tick says how far the use is behind the time."""
        reset = NOW + dt.timedelta(hours=84)
        cards = [guts.Card("OpenAI Codex", [guts.Window("168h", 10, reset, 7 * 86400)], NOW),
                 guts.Card("Claude Team", [guts.Window("seven_day", 10, reset, 7 * 86400), guts.Window("Fable weekly", 10, reset, 7 * 86400)], NOW),
                 guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 10, reset, 7 * 86400)], NOW),
                 guts.Card("Codex Team", [guts.Window("5h", 100, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True),
                                          guts.Window("168h", 10, reset, 7 * 86400)], NOW, allowed=False)]
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              return Array.from(document.querySelectorAll('.row'), row => {
                const [track, due, fill] = ['.clip', '.due', '.fill'].map(s => getComputedStyle(row.querySelector(s)).backgroundColor);
                return [contrast([track, due], [track]), contrast([track, due], [fill])];
              });
            """):
            self.assertEqual(len(theme), 5)
            self.assertGreaterEqual(min(map(min, theme)), 1.5, theme)

    def test_what_waits_to_be_used_shows_in_a_high_contrast_theme(self):
        """Replicata: at least four fifths of every week are left halfway through, and neither Team Codex nor Team can be used for the
        next hour. Turn on a high-contrast theme, which replaces all colors by a few.
        Expectata: on all four bars, the stretch between the fill and the tick can be told from the fill and from the empty part.
        Resultata if red: with the theme, only the tick says how far the use is behind the time."""
        week = guts.Window("168h", 10, NOW + dt.timedelta(hours=84), 7 * 86400)
        short = lambda quota: guts.Window(quota, 100, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True)
        claude = quals.OutputQuals.claude_card("Claude Team", 20, 20)
        cards = [guts.Card("OpenAI Codex", [week], NOW), guts.Card("Codex Team", [short("5h"), week], NOW, allowed=False),
                 dataclasses.replace(claude, windows=[short("five_hour"), *claude.windows])]
        # GrayText is a dark red in the theme that Chrome emulates. A lighter gray is harder to tell from the empty part.
        page = guts.html_page(cards, at=NOW).replace("GrayText", "#808080")
        rows = inspect_window(page, CONTRAST + """
          return Array.from(doc.querySelectorAll('.row'), row => {
            const [track, due, fill] = ['.clip', '.due', '.fill'].map(s => view.getComputedStyle(row.querySelector(s)).backgroundColor);
            return [contrast([track, due], [track]), contrast([track, due], [fill])];
          });
        """, quals.HIGH_CONTRAST)
        self.assertEqual(len(rows), 4)
        self.assertGreaterEqual(min(map(min, rows)), 1.5, rows)

    def test_figures_can_be_read_on_every_color(self):
        """Replicata: open the dashboard with every quota at 97%, in light and in dark mode. Do it again when Codex's week is used up and
        Team Codex waits for its five hours.
        Expectata: the figures on a fill contrast with it, whatever its color, gray too.
        Resultata if red: in one of the two modes, a model's percentage and countdown are hard to read."""
        week = lambda used, quota="168h": guts.Window(quota, used, NOW + dt.timedelta(days=2), 7 * 86400)
        colored = [guts.Card(service, [week(97, quota) for owner, quota in guts.BAR_META if owner == service], NOW)
                   for service in dict.fromkeys(service for service, _ in guts.BAR_META)]
        short = guts.Window("5h", 100, NOW + dt.timedelta(hours=1), 5 * 3600, burst=True)
        gray = [guts.Card("OpenAI Codex", [week(100)], NOW), guts.Card("Codex Team", [short, week(97)], NOW, allowed=False)]
        for cards, bars in (colored, len(guts.BAR_META)), (gray, 2):
            for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
                  return Array.from(document.querySelectorAll('.row'), row => {
                    const [figures, fill] = ['.pct', '.fill'].map(s => getComputedStyle(row.querySelector(s)));
                    return [row.querySelector('.name').textContent, contrast([colors(figures.backgroundImage)[0]], [fill.backgroundColor])];
                  });
                """):
                self.assertEqual(len(theme), bars)
                self.assertGreaterEqual(min(contrast for _, contrast in theme), 4.5, theme)

    def test_level_of_a_graph_is_in_front_of_its_hatching(self):
        """Replicata: Fable and the other models have used up quota of each other. Open their graphs on a phone, where the numbers of
        the scale are inside.
        Expectata: the "100%" at the top is in front of the hatching.
        Resultata if red: the hatching, which is not transparent, hides the number."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude Team", 75.2, 40)], at=NOW).replace(
            "</head>", "<style>.plot::before, .plot .lost { pointer-events: auto !important; }</style></head>")
        self.assertEqual(inspect_window(page, """
          doc.querySelectorAll('.trend').forEach(trend => { trend.open = true; });
          at(390, 800);
          return Array.from(doc.querySelectorAll('.row .plot'), plot => {
            const {left, top, width, height} = view.getComputedStyle(plot, '::before'), box = plot.getBoundingClientRect();
            const middle = [box.left + parseFloat(left) + parseFloat(width) / 2, box.top + parseFloat(top) + parseFloat(height) / 2];
            // The number belongs to the plot.
            return doc.elementsFromPoint(...middle).find(e => e === plot || e.matches('.lost')) === plot;
          });
        """), [True, True])

    def test_lost_quota_lies_on_the_ground_of_the_page(self):
        """Replicata: the models of two Claude accounts have used up quota of each other, and Claude Code is signed in to one of the
        accounts. Look at the hatching on their bars and on their graphs, in light and in dark mode.
        Expectata: on every row, what is between its lines has the color of the page, and not that of the empty part of the bar.
        Resultata if red: quota that is lost looks like quota that is left, or the same loss like two kinds of it."""
        cards = [quals.OutputQuals.claude_card(service, 75.2, 40) for service in guts.CLAUDE_LOGINS]
        for theme in inspect_themes(guts.html_page(cards, at=NOW, active={"Claude Team"}), CONTRAST + """
              const page = [getComputedStyle(document.body).backgroundColor];
              return Array.from(document.querySelectorAll('.row'), row => [['.clip', '::before'], ['.plot .lost']].map(
                ([s, part]) => contrast(['red', getComputedStyle(row.querySelector(s), part).backgroundColor], page)));
            """):
            self.assertEqual(len(theme), 4)
            for contrast in itertools.chain(*theme):
                self.assertAlmostEqual(contrast, 1, places=2)

    def test_hatching_is_on_the_ground_of_a_high_contrast_theme(self):
        """Replicata: Team's week is 75.2% used, with Fable at 40% of its limit, and Claude Code is signed in to Team. Turn on a
        high-contrast theme, which replaces all colors by a few. Look at the hatched ends of Team's two bars, and at the hatched tops
        of their graphs.
        Expectata: between the lines is the theme's own background.
        Resultata if red: on a theme's black, the lost quota is the brightest part of the page."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude Team", 75.2, 40)], at=NOW, active={"Claude Team"})
        self.assertEqual(inspect_window(page, """
          const ground = (element, part) => view.getComputedStyle(element, part).backgroundColor;
          return Array.from(doc.querySelectorAll('.row'), row => [['.clip', '::before'], ['.plot .lost']].map(
            ([s, part]) => ground(row.querySelector(s), part) === ground(doc.body)));
        """, quals.HIGH_CONTRAST), [[True, True]] * 2)

    def test_list_of_waste_takes_no_room_from_the_bars(self):
        """Replicata: some of Antigravity's quota, whose name is the longest, went to waste. Open the dashboard 1280 pixels wide.
        Expectata: the bars start where they would without the list at the foot.
        Resultata if red: a number and a name at the foot take almost a tenth of the length of every bar."""
        weeks = [guts.Window(quota, 35, NOW + dt.timedelta(days=2), 7 * 86400) for owner, quota in guts.BAR_META if owner == "Antigravity"]
        page = guts.html_page([guts.Card("Antigravity", weeks, NOW)], at=NOW,
                              waste={"Antigravity": {week.name: {int(NOW.timestamp() // 86400): 0.65} for week in weeks}})
        self.assertEqual(*inspect_window(page, """
          at(1280, 800);
          const bar = doc.querySelector('.row-meter'), left = bar.getBoundingClientRect().left;
          doc.querySelector('.waste ul').remove();
          return [left, bar.getBoundingClientRect().left];
        """))

    def test_days_show_on_the_empty_part_of_a_bar(self):
        """Replicata: open the dashboard when nothing of Codex's week is used, in light and in dark mode.
        Expectata: the notches between the days can be told from the empty bar that they are in.
        Resultata if red: they only show where the bar is filled, so nothing says how many days are left."""
        for notch in inspect_themes(guts.html_page([quals.OutputQuals.codex_week("OpenAI Codex", 0)], at=NOW), CONTRAST + """
              const [bar, notches] = [undefined, '::after'].map(part => getComputedStyle(document.querySelector('.clip'), part));
              return Math.max(...colors(notches.backgroundImage).map(color => contrast([bar.backgroundColor], [bar.backgroundColor, color])));
            """):
            self.assertGreaterEqual(notch, 1.15)

    def test_focused_countdown_has_a_ring_that_shows(self):
        """Replicata: go to a countdown with the Tab key, on a bar that is almost full, on one that is used up and on one that is almost
        empty, in light and in dark mode.
        Expectata: the ring around the countdown stands out from the bar. The thin bar above, which lies on the color of the row,
        covers no part of it.
        Resultata if red: Enter sets an alarm, and nothing shows for which row."""
        cards = [quals.OutputQuals.codex_week(service, used) for service, used in (("OpenAI Codex", 97), ("Codex Team", 100))]
        cards.append(guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 1, NOW + dt.timedelta(days=9), 31 * 86400)], NOW))
        for theme in inspect_themes(guts.html_page(cards, at=NOW), CONTRAST + """
              return Array.from(document.querySelectorAll('.row'), row => {
                const [reset, clip, fill, thin] = ['.reset', '.clip', '.fill', '.burst'].map(s => row.querySelector(s));
                const right = e => e.getBoundingClientRect().right;
                reset.focus({focusVisible: true});
                const {outlineColor, outlineStyle, outlineOffset, outlineWidth} = getComputedStyle(reset);
                return [outlineStyle, contrast([outlineColor], [getComputedStyle(right(fill) > right(clip) - .05 * clip.offsetWidth ? fill : clip).backgroundColor]),
                        reset.getBoundingClientRect().top - parseFloat(outlineOffset) - parseFloat(outlineWidth) - thin.getBoundingClientRect().bottom];
              });
            """):
            self.assertEqual(len(theme), 3)
            for style, contrast, gap in theme:
                self.assertNotEqual(style, "none")
                self.assertGreaterEqual(contrast, 3, theme)
                self.assertGreaterEqual(gap, 0, theme)

    def test_dots_are_cut_out_of_the_ground_of_their_graph(self):
        """Replicata: Codex is signed in to an account that can't be read any more. Team Codex can be read. Put the mouse on the graph of
        each, and on the graph of waste.
        Expectata: the ring around each dot has the color that is behind the lines there. Both accounts' graphs have the same ground.
        The waste lies right on the page.
        Resultata if red: a dull ring is around the dots, or the history of a failed account is on a ground as red as the failure."""
        read = quals.OutputQuals.codex_week("Codex Team", 60)
        waste = {"Codex Team": {"168h": {int(NOW.timestamp() // 86400) - 1: 0.5}}}
        cards = [dataclasses.replace(read, service="OpenAI Codex", error="HTTP 500"), read]
        for graphs in inspect_themes(guts.html_page(cards, at=NOW, active={"OpenAI Codex"}, waste=waste), CONTRAST + """
              const page = getComputedStyle(document.body).backgroundColor;
              // The ground of a row in use is the picture of its border.
              const ground = plot => [page, ...colors(getComputedStyle(plot.closest('.row') ?? plot).borderImageSource).slice(-1), getComputedStyle(plot).backgroundColor];
              const reference = ground(document.querySelector('.row:not(.is-error) .plot'));
              return Array.from(document.querySelectorAll('.plot'), plot => {
                plot.classList.add('is-active');
                return [contrast(ground(plot), plot.closest('.row') ? reference : [page]),
                        ...Array.from(plot.querySelectorAll('i, .pace-dot'), dot => contrast(ground(plot), [getComputedStyle(dot).borderTopColor]))];
              });
            """):
            self.assertEqual([len(graph) for graph in graphs], [3, 3, 2])
            for contrast in itertools.chain(*graphs):
                self.assertAlmostEqual(contrast, 1, places=3)

    def test_used_up_bar_is_no_empty_one(self):
        """Replicata: Codex's week is used up. Team Codex's is halfway through, and 10% of it is used. Look at both bars in light and
        in dark mode.
        Expectata: the gray of the full bar is easy to tell from that of an empty one, and from the pale stretch between Team's fill
        and its tick.
        Resultata if red: in dark mode 100% looks like 0%, and in either mode like what waits to be used."""
        week = quals.OutputQuals.codex_week
        half = guts.Card("Codex Team", [guts.Window("168h", 10, NOW + dt.timedelta(hours=84), 7 * 86400)], NOW)
        for empty, pale in inspect_themes(guts.html_page([half, week("OpenAI Codex", 100)], at=NOW), CONTRAST + """
              const color = s => getComputedStyle(document.querySelector(s)).backgroundColor;
              const full = [color('.is-exhausted .fill')], track = [color('.row:not(.is-exhausted) .clip')];
              return [contrast(full, track), contrast(full, [...track, color('.row:not(.is-exhausted) .due')])];
            """):
            self.assertGreaterEqual(empty, 1.9)
            self.assertGreaterEqual(pale, 1.2)

    def test_reason_for_a_failure_is_beside_its_own_bar(self):
        """Replicata: two accounts could not be read. Open the first one's row, in a wide window and on a phone.
        Expectata: the reason is closer to the bar above it than to the next row.
        Resultata if red: it looks like the next account's."""
        cards = [guts.Card(service, [], NOW, error="HTTP 500") for service in ("OpenAI Codex", "Codex Team")]
        for above, below in inspect_window(guts.html_page(cards, at=NOW), """
          const box = e => e.getBoundingClientRect(), [row, next] = doc.querySelectorAll('.row');
          row.querySelector('.trend').open = true;
          return [1280, 390].map(width => {
            at(width, 800);
            const reason = box(row.querySelector('.diagnostic'));
            return [reason.top - box(row.querySelector('.row-meter')).bottom, box(next.querySelector('.name')).top - reason.bottom];
          });
        """):
            self.assertGreaterEqual(above, 4)
            self.assertLess(above, below)

    def test_a_row_has_one_baseline(self):
        """Replicata: open the dashboard in a wide window and on a phone.
        Expectata: in the wide window the letters and digits of a row's name, its signs and its large bar stand on one line, and the
        five hours are above it. On the phone the large bar is below the rest, and what is on it has a line of its own.
        Resultata if red: a row looks crooked."""
        card = guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW)
        wide, phone = inspect_window(guts.html_page([card], at=NOW), """
          // An empty box beside a text has its lower edge on the text's baseline.
          function baseline(selector) {
            const texts = doc.createTreeWalker(doc.querySelector(selector), NodeFilter.SHOW_TEXT);
            while (!texts.nextNode().data.trim());
            const line = doc.createElement('span'), box = doc.createElement('span'), text = texts.currentNode;
            box.style.display = 'inline-block';
            text.replaceWith(line);
            line.append(text, box);
            return box.getBoundingClientRect().bottom;
          }
          return [1280, 390].map(width => {
            at(width, 800);
            return ['.burst', '.name', '.reset-credit', '.extra-usage', '.pct', '.reset'].map(baseline);
          });
        """)
        for line in (wide[1:], phone[1:4], phone[4:]):
            self.assertLess(max(line) - min(line), 0.5, line)
        self.assertLess(wide[0], wide[1] - 12)
        self.assertLess(phone[0], phone[4] - 12)

    def test_marks_end_before_the_next_bar(self):
        """Replicata: open the dashboard on phones of three sizes, with two Claude accounts. The ticks of one are below its five
        hours.
        Expectata: the ticks and the bracket stick out of their bar. The end of a tick is behind the five hours where it reaches
        them, that of the bracket never, and no mark reaches the next row's five hours.
        Resultata if red: a mark looks like a notch in another bar, or runs through a countdown, or the bracket has lost an arm."""
        cards = [guts.Card(service, guts.parse_claude(fixture)[0], NOW - dt.timedelta(minutes=1))
                 for service, fixture in (("Claude plan", CLAUDE_FIXTURE), ("Claude Team", quals.TEAM_FIXTURE))]
        rows = inspect_window(guts.html_page(cards, at=NOW), """
          const box = e => e.getBoundingClientRect();
          // The bracket can be hit beside its line, too.
          const drawn = e => ({...box(e).toJSON(), right: box(e).right - (parseFloat(view.getComputedStyle(e, '::before').right) || 0)});
          return [360, 390, 430].flatMap(width => {
            at(width, 1220);
            return Array.from(doc.querySelectorAll('.row'), row => {
              row.scrollIntoView({block: 'center'});
              const five = row.querySelector('.burst'), [bar, above] = [row.querySelector('.row-meter'), five].map(box);
              const next = row.nextElementSibling ? box(row.nextElementSibling.querySelector('.burst')).top : Infinity;
              return ['.now', '.ghost', '.fable-limit'].flatMap(kind => Array.from(row.querySelectorAll(kind), drawn).map(mark => ({
                kind, beside: mark.right <= above.left || above.right <= mark.left,
                behind: five.contains(doc.elementFromPoint((mark.left + mark.right) / 2, mark.top + 1)),
                ends: [mark.top < bar.top, bar.bottom < mark.bottom, mark.bottom <= next]
              })));
            });
          });
        """)
        marks = [mark for row in rows for mark in row]
        self.assertEqual({(mark["kind"], mark["beside"]) for mark in marks},
                         {(".now", True), (".now", False), (".ghost", True), (".ghost", False), (".fable-limit", True)})
        for mark in marks:
            self.assertEqual((mark["behind"], mark["ends"]), (not mark["beside"], [True] * 3), mark)

    def test_five_hours_leave_room_for_the_signs(self):
        """Replicata: on phones of two sizes, press the lower edge of each sign on a row: the free resets, the extra usage, the switch.
        Expectata: each press lands on its sign.
        Resultata if red: a finger on the switch sets the alarm of the five hours, which are right below it."""
        card = guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW, benefits=guts.Benefits(resets=2, extra="$1,234.56"))
        presses = inspect_window(guts.html_page([card], at=NOW), """
          return [390, 344].flatMap(width => {
            at(width, 800);
            return Array.from(doc.querySelectorAll('.row-head .benefits-badge'), sign => {
              const content = doc.createRange();
              content.selectNodeContents(sign);
              const {left, right, bottom} = content.getBoundingClientRect();
              return [sign.className, sign.contains(doc.elementFromPoint((left + right) / 2, bottom - 1))];
            });
          });
        """)
        self.assertEqual(len({kind for kind, _ in presses}), 3)
        self.assertEqual([kind for kind, hit in presses if not hit], [])

    def test_readout_covers_no_bar(self):
        """Replicata: open the graph of the first row and move the mouse along it. Do that again in a window that ends right below
        the graph. Then slide a finger along it on a touch screen, and again once the graph's upper edge is at the window's.
        Expectata: the readout for the mouse is on none of the bars. That for the finger is above the graph, where no hand
        hides it. Neither is ever cut off by the window.
        Resultata if red: the readout hides the numbers that it belongs to, or can't be read itself."""
        week = quals.OutputQuals.codex_week
        page = guts.html_page([week("OpenAI Codex", 35), week("Codex Team", 38)], at=NOW)
        checks = """
          const box = e => e.getBoundingClientRect(), row = doc.querySelector('.row'), plot = row.querySelector('.plot');
          const read = share => {
            const {left, width} = box(plot);
            plot.dispatchEvent(new view.PointerEvent('pointermove', {pointerType: 'mouse', clientX: left + share * width}));
            return box(plot.querySelector('.callout'));
          };
          const reads = () => [0, .3, .6, 1].map(read);
          const overlap = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom;
          const visible = () => reads().every(({top, bottom}) => 0 <= top && bottom <= view.innerHeight);
          row.querySelector('.trend').open = true;
          at(1280, 800);
          const bars = [...doc.querySelectorAll('.row-meter, .burst')].map(box);
          const free = reads().every(r => !bars.some(bar => overlap(r, bar))), above = reads().every(r => r.bottom <= box(plot).top);
          const fits = [visible()];
          at(1280, box(plot).bottom + 5);
          fits.push(visible());
          view.scrollTo(0, box(plot).top);
          return [free, above, [...fits, visible(), view.scrollY > 0]];
        """
        # For the finger, (hover: none) is true and (hover: hover) isn't, as on a tablet with a mouse. Chrome can emulate only one without it.
        finger = page.replace("(hover: none)", "(hover)").replace("(hover: hover)", "(hover: none)")
        (mouse_free, _, mouse_fits), (_, finger_above, finger_fits) = (inspect_window(screen, checks) for screen in (page, finger))
        self.assertTrue(mouse_free)
        self.assertTrue(finger_above)
        self.assertEqual((mouse_fits, finger_fits), ([True] * 4, [True] * 4))

    def test_week_before_is_easier_to_see_than_the_days(self):
        """Replicata: open the graph of Codex, whose last week is known too, in light mode and in dark mode.
        Expectata: in both, the line of the week before stands out more than the lines between the days.
        Resultata if red: a line that says something fades behind the paper that it's drawn on."""
        card = quals.OutputQuals.codex_week("OpenAI Codex", 35)
        start = guts.window_start(card.windows[0]).timestamp()
        before = {guts.history_key(card, card.windows[0]): [[(start, 0), (start + 6 * 86400, 80)]]}
        for week, days in inspect_themes(guts.html_page([card], at=NOW, previous=before), CONTRAST + """
          const style = s => getComputedStyle(document.querySelector(s)), paper = ['body', '.plot'].map(s => style(s).backgroundColor);
          const {stroke, opacity} = style('.previous'), line = colors(style('.plot').backgroundImage).at(-1);
          return [stroke.replace('rgb(', 'rgba(').replace(')', `, ${opacity})`), line].map(color => contrast(paper, [...paper, color]));
        """):
            self.assertGreater(days, 1.05)
            self.assertGreater(week, days)

    def test_rows_footer_and_duet_field_have_room(self):
        """Replicata: open the dashboard with a Codex row and a Duet row, in a wide window and on a phone, and start editing Duet's
        amount.
        Expectata: a gap between each label and its bar, which is beside it in the wide window and below it on the phone, a line
        with space on both sides between the rows and the foot of the page, and a field wide enough for an amount such as
        219.50/500.
        Resultata if red: labels sit on their bars, the foot runs into the last row, or the amount being typed is cut off."""
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 guts.Card("Claude Duet", [guts.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)]
        for gap, line, color, background, above, below, text, field in inspect_window(guts.html_page(cards, at=NOW), """
          const box = e => e.getBoundingClientRect(), rows = [...doc.querySelectorAll('.row')];
          const footer = doc.querySelector('footer'), button = doc.querySelector('.duet-btn');
          button.disabled = false;
          button.click();
          const input = doc.querySelector('.duet-input');
          return [[1280, 'left', 'right'], [390, 'top', 'bottom']].map(([width, start, end]) => {
            at(width, 800);
            return [Math.min(...rows.map(r => box(r.querySelector('.row-meter'))[start] - box(r.querySelector('.row-head'))[end])),
                    parseFloat(view.getComputedStyle(footer).borderTopWidth), view.getComputedStyle(footer).borderTopColor,
                    view.getComputedStyle(doc.body).backgroundColor,
                    box(footer).top - box(rows.at(-1)).bottom, box(footer.firstElementChild).top - box(footer).top,
                    input.scrollWidth, input.clientWidth];
          });
        """):
            self.assertGreaterEqual(gap, 4)
            self.assertGreaterEqual(line, 1)
            self.assertNotIn(color, (background, "rgba(0, 0, 0, 0)"))
            self.assertGreaterEqual(min(above, below), 12)
            self.assertLessEqual(text, field)

    def test_used_up_bar_is_faded(self):
        """Replicata: open the dashboard with Codex at 99% of its week, and Team Codex at 100%.
        Expectata: at 100% the bar's color is closer to that of an empty one. It's gray, too.
        Resultata if red: a quota that is used up looks like one that still has something left."""
        cards = [quals.OutputQuals.codex_week(service, used) for service, used in (("OpenAI Codex", 99), ("Codex Team", 100))]
        (usable, colored), (used_up, gray) = inspect_page(cards, CONTRAST + """
          const usable = '.row:not(.is-exhausted) ', style = s => getComputedStyle(document.querySelector(s));
          return [usable, '.is-exhausted '].map(row => [
            contrast(...[row + '.fill', usable + '.clip'].map(s => [style(s).backgroundColor])), style(row + '.row-meter').filter]);
        """)
        self.assertLess(used_up, usable)
        self.assertEqual((colored, gray), ("none", "grayscale(1)"))

    def test_buttons_stay_legible_under_the_mouse(self):
        """Replicata: Team's login has run out, and the personal account can be switched to. Move the mouse over the button that
        signs the Team account in again and over the one that switches. Do it again after both have failed.
        Expectata: both icons always contrast with what is behind them. The mouse changes the buttons, and so does the failure.
        Resultata if red: the icon that says what the button does vanishes just before the click. Or a button that failed looks as if
        nobody had clicked it (seen Dec 24)."""
        cards = [guts.Card("Claude Team", [], NOW, error="401", sign_in="claude auth login"), quals.OutputQuals.codex_week("OpenAI Codex", 35)]
        page = guts.html_page(cards, at=NOW, active={"Codex Team"}).replace(":hover", ".hovered")
        dom = browser_dom(page, NOW, "<output></output><script>" + CONTRAST + """
          const look = button => {
            const {color, backgroundColor} = getComputedStyle(button), page = getComputedStyle(document.body).backgroundColor;
            return [contrast([page, backgroundColor, color], [page, backgroundColor]), backgroundColor, color];
          };
          document.querySelector('output').textContent = JSON.stringify([...document.querySelectorAll('[data-switch]')].map(button => {
            button.disabled = false;
            return [false, true].flatMap(failed => [false, true].map(hovered => {
              button.classList.toggle('is-switch-error', failed);
              button.classList.toggle('hovered', hovered);
              return look(button);
            }));
          }));
        </script>""")
        buttons = json.loads(html.unescape(re.search("<output>(.*?)</output>", dom)[1]))
        self.assertGreaterEqual(len(buttons), 2)
        for looks in buttons:
            contrasts, backgrounds, colors = zip(*looks, strict=True)
            self.assertGreaterEqual(min(contrasts), 3)
            for i in 0, 2:
                self.assertNotEqual(backgrounds[i], backgrounds[i + 1])
            self.assertEqual(len(set(zip(backgrounds, colors))), 4)

    def test_triangle_and_refresh_icon_are_easy_to_hit(self):
        """Replicata: in a wide window and on a phone so narrow that one name takes two lines, press the triangle and the refresh icon
        of each row, too high or too low.
        Expectata: both react in the whole height of the row, and the icon still does while it is pressed. Only on the phone, where the
        bar is below the name, the triangle ends where a bar below a name of one line begins.
        Resultata if red: a click that is a few pixels off does nothing, or one on the bar opens the graph."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in guts.CODEX_LOGINS] + [guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW)]
        wide, narrow = inspect_window(guts.html_page(cards, at=NOW).replace(":active", ".pressed"), """
          return [1280, 280].map(width => {
            at(width, 800);
            return Array.from(doc.querySelectorAll('.row'), row => {
              const {top, bottom} = row.getBoundingClientRect(), rows = Array.from({length: Math.round(bottom - top)}, (_, i) => top + i);
              return {height: rows.length, bar: row.querySelector('.row-meter').getBoundingClientRect().top - top,
                      hit: ['.trend > summary', '.refresh-btn'].map(s => {
                const target = row.querySelector(s), {left, right} = target.getBoundingClientRect();
                target.disabled = false;
                target.style.transition = 'none';
                target.classList.add('pressed');
                return rows.filter(y => target.contains(doc.elementFromPoint((left + right) / 2, y))).length;
              })};
            });
          });
        """)
        self.assertEqual((len(wide), len(narrow)), (4, 4))
        for row in wide + narrow:
            self.assertEqual(row["hit"][1], row["height"])
        for row in wide:
            self.assertEqual(row["hit"][0], row["height"])
        first = min(row["bar"] for row in narrow)
        self.assertLess(first, max(row["bar"] for row in narrow))
        for row in narrow:
            self.assertEqual(row["hit"][0], first)

    def test_pressed_button_stays_under_the_mouse(self):
        """Replicata: press a row's refresh icon at its very edge. Do the same with the switch between accounts.
        Expectata: both are as large as before while they are pressed.
        Resultata if red: the button shrinks away from the mouse before the release, so the click does nothing."""
        page = guts.html_page([quals.OutputQuals.codex_week("OpenAI Codex", 35)], at=NOW).replace(":active", ".pressed")
        for before, pressed in inspect_window(page, """
          return ['.refresh-btn', '.row-head .switch'].map(s => {
            const button = doc.querySelector(s);
            button.disabled = false;
            button.style.transition = 'none';
            const before = button.getBoundingClientRect();
            button.classList.add('pressed');
            return [before, button.getBoundingClientRect()];
          });
        """):
            self.assertGreater(before["width"], 0)
            self.assertEqual(before, pressed)

    def test_focus_ring_is_never_cut_off(self):
        """Replicata: go through the whole page with the Tab key, in a wide window and on a phone.
        Expectata: the ring around the current control is always completely inside the window.
        Resultata if red: the ring of a control at the edge of the window lacks a side."""
        cards = [quals.OutputQuals.claude_card("Claude Team", 75.2, 40), quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 guts.Card("Claude Duet", [guts.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)]
        count, cut = inspect_window(guts.html_page(cards, at=NOW, active={"OpenAI Codex"}), """
          doc.querySelectorAll('details').forEach(d => d.open = true);
          doc.querySelectorAll('button').forEach(b => b.disabled = false);
          const stops = [...doc.querySelectorAll('a, button, input, summary, [tabindex="0"]')].filter(e => e.getClientRects().length);
          return [stops.length, [1280, 390].flatMap(width => {
            at(width, 1220);
            return stops.flatMap(e => {
              e.focus({focusVisible: true});
              const {outlineStyle, outlineWidth, outlineOffset} = view.getComputedStyle(e), {left, right} = e.getBoundingClientRect();
              const out = parseFloat(outlineWidth) + parseFloat(outlineOffset);
              return outlineStyle === 'none' || left < out || right + out > width ? [[width, e.outerHTML.slice(0, 80), outlineStyle, left, right, out]] : [];
            });
          })];
        """)
        self.assertGreater(count, 20)
        self.assertEqual(cut, [])

    def test_age_of_a_fresh_reading_stays_in_the_background(self):
        """Replicata: open the dashboard. Look at it a minute after a reading and, without another one, after 20 minutes.
        Expectata: at first the age of the reading and its refresh icon are fainter than all other gray text. In the end the age
        stands out, in another color.
        Resultata if red: the least important thing on the page is loud on every row, or nothing shows that a reading is old."""
        (icon, age, gray), (_, old, orange) = inspect_window(guts.html_page([quals.OutputQuals.codex_week("OpenAI Codex", 35)], at=NOW), """
          return [60, 1200].map(seconds => {
            at(1280, 800, seconds);
            const [icon, age] = ['.refresh-btn svg', '.age'].map(s => view.getComputedStyle(doc.querySelector(s)));
            return [Number(icon.opacity), Number(age.opacity), age.color];
          });
        """)
        self.assertLess(max(icon, age), old)
        self.assertNotEqual(gray, orange)

    def test_dark_mode_reaches_the_page(self):
        """Replicata: open a page with a failed Duet row in Chrome in light mode, then in dark mode.
        Expectata: in dark mode the page is dark.
        Resultata if red: the page ignores the setting."""
        page = guts.html_page([guts.Card("Claude Duet", [], NOW, error="missing")], at=NOW)
        light, dark = inspect_themes(page, "return getComputedStyle(document.body).backgroundColor;")
        self.assertNotEqual(light, dark)

    def test_codex_permission_and_missing_deadlines(self):
        """Replicata: a short usage value rounds to 100 but Codex still permits use, then reports
        a block and no short reset time. Expectata: follow the provider's actual permission and keep
        the week visible. Resultata if red: an invented wait or the whole account disappears."""
        r = quals.CODEX_FIXTURE
        limits = r["rateLimits"]
        short = dict(limits["primary"], usedPercent=100)
        other = quals.OutputQuals.codex_week("Codex Team", 90)
        for allowed, reset in ((True, short["resetsAt"]), (False, None)):
            with self.subTest(allowed=allowed):
                data = dict(r, ordinaryUsageAllowed=allowed,
                            rateLimits=dict(limits, primary=dict(short, resetsAt=reset)))
                with mock.patch.object(guts, "codex_rate_limits", return_value=(data, guts.TokenUsage())):
                    card = guts.codex_card("OpenAI Codex")
                self.assertIsNone(card.error)
                first, second = guts.priority_rows([card, other], NOW)[0]
                self.assertIs(first.card if allowed else second.card, card)
                row = quals.OutputQuals.rows(guts.html_page([card], at=NOW))["Codex"]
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
        card.benefits = guts.Benefits(2, (first_exp, second_exp))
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
        """Replicata: a personal Claude token in the Team folder expires.
        Expectata: name the mismatch before invoking Claude. Resultata if red: the wrong login is
        refreshed, then the user is advised to renew an account they did not request."""
        h = Home(team=False)
        h.write_login(".claude-team", "WRONG", "Claude plan", 0)
        h.fake_claude({})
        with h.env():
            c = guts.claude_card("Claude Team")
            self.assertIn(guts.CLAUDE_LOGINS["Claude plan"].org, c.error)
            self.assertFalse(os.path.exists(os.path.join(h.dir, "claude.log")))

    def test_usage_without_absolute_spend(self):
        """Replicata: extra usage reports only a percentage.
        Expectata: preserve it without inventing money or consuming a weekly budget.
        Resultata if red: real usage disappears behind an absent amount."""
        data = {"is_enabled": True, "used_credits": None, "utilization": 14.75}
        c = guts.Card("Claude Team", [], NOW, benefits=guts.claude_benefits(data))
        self.assertIn("14.75%", guts.benefits_html(c, NOW))

    def test_quota_without_a_sibling(self):
        """Replicata: Codex reports a lone short quota or a percentage with no window duration.
        Expectata: it remains visible, with the correct account and no second rank.
        Resultata if red: the only reading for a login vanishes, or it invents a weekly deadline."""
        for minutes in (300, None):
            short = dict(quals.CODEX_FIXTURE["rateLimits"]["primary"], windowDurationMins=minutes)
            limits = dict(quals.CODEX_FIXTURE["rateLimits"], primary=short, secondary=None)
            windows, _ = guts.parse_codex(dict(quals.CODEX_FIXTURE, rateLimits=limits))
            card = guts.Card("Codex Team", windows, NOW)
            self.assertFalse(guts.priority_rows([card], NOW)[0])
            with Home().env(), mock.patch.object(guts, "now", return_value=NOW):
                page = guts.draw_dashboard([card])
            [(label, row)] = quals.OutputQuals.service_rows(page, "Codex Team").items()
            self.assertIn(guts.BAR_META["Codex Team", "168h"][0], label)
            self.assertIn(">12%<", row)

    def test_account_with_credits_and_no_recurring_limit(self):
        """Replicata: Codex returns credits but both recurring windows are null.
        Expectata: its reset pill, $0 pill, and refresh control remain available without a fabricated percent.
        Resultata if red: the whole account disappears or looks like 0% used."""
        limits = dict(quals.CODEX_FIXTURE["rateLimits"], primary=None, secondary=None,
                      credits={"hasCredits": True, "unlimited": False, "balance": "87.512"})
        data = dict(quals.CODEX_FIXTURE, rateLimits=limits)
        with mock.patch.object(guts, "codex_rate_limits", return_value=(data, guts.TokenUsage())):
            card = guts.codex_card("OpenAI Codex")
        self.assertIsNone(card.error)
        rows = quals.OutputQuals.service_rows(guts.html_page([card], at=NOW), card.service)
        self.assertEqual(len(rows), 1)
        row = next(iter(rows.values()))
        self.assertIn('data-count="1"', row)
        self.assertIn(">$0<", row)
        self.assertIn(">—<", row)

    def test_codex_short_block_expires(self):
        """Replicata: a denied Codex login has its whole week available after the short reset.
        Expectata: both an open page and a redraw release that timed block, while an undated
        denial remains gray. Resultata if red: the countdown vanishes but nothing becomes usable."""
        windows, _ = guts.parse_codex(quals.CODEX_FIXTURE)
        short, week = windows
        short.used_pct = 100
        card = guts.Card("OpenAI Codex", windows, NOW, allowed=False)
        other = quals.OutputQuals.codex_week("Codex Team", 90)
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
        self.assertFalse(guts.waiting(card, short, short.resets_at))
        self.assertTrue(guts.waiting(other, None, short.resets_at))

    def test_refusal_outlasts_five_hours_that_were_not_used_up(self):
        """Replicata: Codex refuses an account whose five hours are 40% used and whose week is 60% used. Leave the page
        open until the five hours are over.
        Expectata: the row is still gray, like a redraw at that moment, because only the next reading can say that Codex
        allows the account again.
        Resultata if red: for up to five minutes a refused account looks usable."""
        windows = [guts.Window("5h", 40, NOW + dt.timedelta(minutes=1), 5 * 3600, burst=True),
                   guts.Window("168h", 60, NOW + dt.timedelta(hours=80), 7 * 86400)]
        card = guts.Card("OpenAI Codex", windows, NOW, allowed=False)
        later = NOW + dt.timedelta(minutes=2)
        gray = inspect_page([card], """
          const gray = () => document.querySelector('.row').classList.contains('waiting');
          const before = gray();
          Date.now = () => """ + str(int(later.timestamp() * 1000)) + """;
          window.dispatchEvent(new Event('resize'));
          return [before, gray()];
        """)
        self.assertEqual(gray, [True, "waiting" in guts.html_page([card], later).split("<main")[1].split('"row-head"')[0]])
        self.assertEqual(gray, [True, True])

    def test_find_claude_skips_nonrelease_extension_folder(self):
        """Replicata: a development extension folder exists alongside a numbered Claude Code installation.
        Expectata: find_claude() selects the numbered executable without crashing.
        Resultata if red: a folder without a version number crashes extension lookup."""
        h = Home()
        with h.env():
            exe = h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-2.3.4/resources/native-binary")
            h.fake_claude({}, ".vscode/extensions/anthropic.claude-code-dev/resources/native-binary")
            self.assertEqual(os.path.realpath(guts.find_claude()), exe)

    def test_failed_refresh_keeps_the_last_reading(self):
        """Replicata: the server read Codex at 35%. Three hours later it reads Codex twice more. First the network is down,
        then it is back and Codex is at 36%.
        Expectata: after the failure the row still has the 35%, the countdown, the graph and the time of that reading, and
        is marked as an error that says what went wrong. After the last reading it has the 36% and no error.
        Resultata if red: one failed request wipes a bar until the next one works, five minutes later."""
        later = NOW + dt.timedelta(hours=3)
        week = lambda used, at: dataclasses.replace(quals.OutputQuals.codex_week("OpenAI Codex", used), as_of=at)
        replies = iter([guts.Card("OpenAI Codex", [], later, error="URLError: no route to host"), week(36, later)])
        seen = []
        with Home().env(), mock.patch.object(guts, "now", return_value=later), \
                mock.patch.object(guts, "readers", return_value={"OpenAI Codex": lambda: next(replies)}):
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
        copilot = guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)
        colors = inspect_page([guts.merged(old, guts.Card("OpenAI Codex", [], NOW, error="URLError: no route to host")), copilot], """
          const color = (e, name) => getComputedStyle(e)[name];
          document.body.style.color = 'var(--stale)';
          return Object.fromEntries([...document.querySelectorAll('.row')].map(row =>
            [row.querySelector('.name').textContent, color(row.querySelector('.age'), 'color') === color(document.body, 'color')]));
        """)
        self.assertEqual(colors, {"Codex": True, "Copilot": False})

    def codex_after(self, *steps):
        """Codex's row after each of `steps`, which are five minutes apart. A step is a route, and the card that the reader of
        Codex then returns."""
        times = [NOW + i * dt.timedelta(seconds=guts.POLL_S) for i in range(len(steps))]
        read = mock.Mock(side_effect=[dataclasses.replace(card, as_of=at) for at, (_, card) in zip(times, steps)])
        seen = []
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW) as clock, \
                mock.patch.object(guts, "readers", return_value={"OpenAI Codex": read}):
            handler = golemetry.make_handler()
            for clock.return_value, (route, _) in zip(times, steps):
                request = f"POST {route} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n"
                self.assertEqual(quals.OutputQuals.send_bytes(handler, request.encode())[0], 204)
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                seen += quals.OutputQuals.rows(page).values()
        return seen

    # What Codex's reader returns.
    READ = quals.OutputQuals.codex_week("OpenAI Codex", 35)
    DOWN = guts.Card("OpenAI Codex", [], NOW, error="URLError: no route to host")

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
        rows = self.codex_after(("/poll", self.READ), ("/poll", self.DOWN), (guts.refresh_path("OpenAI Codex"), self.DOWN),
                                ("/poll", self.DOWN), ("/poll", self.READ))
        self.assertEqual(["no route" in row for row in rows], [False, False, True, True, False])
        self.assertEqual([" is-loading" in row for row in rows], [False, True, False, False, False])

    def test_click_too_many(self):
        """Replicata: a poll reads Codex. Click its refresh icon again and again, until the provider says that this is too often.
        It refuses the next poll too, and answers the one after that.
        Expectata: the row keeps its reading and tells of no error. Its icon turns and can't be clicked until a read works.
        Resultata if red: the row is red and shows the provider's JSON, for something that mends itself within minutes, or
        further clicks go on asking, which mends nothing (seen Dec 24)."""
        refused = dataclasses.replace(self.DOWN, error="Throttled: HTTP 429", throttled=True)
        click = guts.refresh_path("OpenAI Codex")
        rows = self.codex_after(("/poll", self.READ), (click, self.READ), (click, refused), ("/poll", refused), ("/poll", self.READ))
        self.assertEqual([re.search(r'data-refresh="[^>]* disabled', row) is not None for row in rows], [False, False, True, True, False])
        self.assertEqual([" is-loading" in row for row in rows], [False, False, True, True, False])
        for row in rows:
            self.assertIn(">35%<", row)
            self.assertNotIn("is-error", row)
            self.assertNotIn("429", row)

    def test_refusals_that_go_on(self):
        """Replicata: the provider refuses the first poll of an account that was never read, answers the next one, and then
        refuses for an hour and a half. It answers once more. Then a click fails for another reason, and the provider refuses
        the poll after that.
        Expectata: a refusal never makes the row red and never shows as an error, whatever came before it. The row waits: its
        icon turns and can't be clicked. There is an age as soon as there is a reading.
        Resultata if red: whoever starts the dashboard a few times in a row has a red row with the provider's JSON, or a `—` that
        looks like a reading made a few seconds ago."""
        refused = dataclasses.replace(self.DOWN, error="Throttled: HTTP 429", throttled=True)
        steps = [("/poll", card) for card in (refused, self.READ, *[refused] * 18, self.READ)]
        rows = self.codex_after(*steps, (guts.refresh_path("OpenAI Codex"), self.DOWN), ("/poll", refused))
        looks = [("is-error" in row, "429" in row, " is-loading" in row, re.search(r'data-refresh="[^>]* disabled', row) is not None)
                 for row in rows]
        waits, fine, failed = (False, False, True, True), (False,) * 4, (True, False, False, False)
        self.assertEqual(looks, [waits, fine, *[waits] * 18, fine, failed, waits])
        self.assertEqual(['class="age' in row for row in rows], [False] + [True] * 22)

    def test_refresh_without_an_answer_says_why(self):
        """Replicata: open the page and move the mouse over a refresh icon. Then the dashboard's server breaks. Click the icon,
        move the mouse away and back.
        Expectata: at first there's no tooltip. After the click, and whenever the mouse is there, the tooltip has the reason.
        The button's name for screen readers stays the same.
        Resultata if red: the icon is red, and only the browser's console knows why."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          const button = document.querySelector("[data-refresh]"), tip = document.getElementById("tip"), seen = [];
          const look = () => seen.push([tip.checkVisibility(), tip.textContent, button.ariaLabel, button.parentElement.className]);
          const mouse = type => button.dispatchEvent(new PointerEvent(type, {pointerType: "mouse"}));
          mouse("pointerenter");
          look();
          button.click();
          setTimeout(() => {
            look();
            mouse("pointerleave");
            look();
            mouse("pointerenter");
            look();
            document.body.dataset.seen = JSON.stringify(seen);
          }, 500);
        </script>""")
        posts, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(posts, [guts.refresh_path("OpenAI Codex")])
        looks = json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1]))
        self.assertEqual([visible for visible, *_ in looks], [False, True, False, True])
        self.assertIn("500", looks[1][1])
        self.assertEqual(looks[3][1], looks[1][1])
        self.assertEqual({name for _, _, name, _ in looks}, {guts.L["refresh"].format(label="Codex")})
        self.assertIn("is-refresh-error", looks[3][3])

    def test_reason_for_a_failed_poll_is_beside_the_icon(self):
        """Replicata: rest the mouse on the refresh icon of a row that is fine. The dashboard's program ends, so the next poll fails.
        Expectata: a tooltip with the reason opens above or below the icon, inside the window.
        Resultata if red: the reason covers the icon and runs out of the window, and the page can be scrolled sideways."""
        page = guts.html_page([self.READ], at=NOW).replace("</script>", """
          window.fetch = async () => { throw new TypeError("there is no server at this address any more"); };
          const button = document.querySelector("[data-refresh]"), tip = document.getElementById("tip"), now = Date.now();
          button.dispatchEvent(new PointerEvent("pointerenter", {pointerType: "mouse"}));
          Date.now = () => now + %d;
          document.dispatchEvent(new Event("visibilitychange"));
          setTimeout(() => {
            const [text, icon] = [tip, button].map(el => el.getBoundingClientRect()), {clientWidth, scrollWidth} = document.documentElement;
            document.body.dataset.seen = JSON.stringify([tip.textContent.includes("no server"), text.bottom <= icon.top || text.top >= icon.bottom,
              text.left >= 0 && text.right <= clientWidth, scrollWidth <= clientWidth]);
          }, 1500);
        </script>""" % (1000 * guts.POLL_S))
        _, dom = quals.browser_session(page, NOW, 2)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])), [True] * 4)

    def test_refresh_icon_says_why_a_reading_is_old(self):
        """Replicata: Codex can't be read any more, Team Codex can. Move the mouse over their refresh icons. Then click Codex's while
        the dashboard's server is broken, and do it again.
        Expectata: at first Codex's icon has a tooltip with the reason why it can't be read, and Team Codex's has none. In the end the
        reason in Codex's is why the click failed.
        Resultata if red: whether to wait or to do something can only be read below the row's graph."""
        page = guts.html_page([self.DOWN, dataclasses.replace(self.READ, service="Codex Team")], at=NOW).replace("</script>", """
          const seen = [], look = () => seen.push(Array.from(document.querySelectorAll("[data-refresh]"), b => b.dataset.tip));
          look();
          document.querySelector(".is-error [data-refresh]").click();
          setTimeout(() => {
            look();
            document.body.dataset.seen = JSON.stringify(seen);
          }, 500);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        before, after = (sorted(tips) for tips in json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])))
        self.assertEqual(before, ["", self.DOWN.error])
        self.assertEqual(after[0], "")
        self.assertIn("500", after[1])

    def test_button_of_a_provider_that_refuses_stays_off(self):
        """Replicata: open the page while Anthropic refuses to be asked again so soon, and Codex doesn't.
        Expectata: Claude's refresh button can't be clicked, Codex's can.
        Resultata if red: the page's script turns every button on, and each click makes the wait no shorter."""
        read = quals.OutputQuals.claude_card("Claude plan", 30, 10)
        refused = guts.merged(guts.merged(read, read), guts.Card("Claude plan", [], NOW, error="Throttled: HTTP 429", throttled=True))
        page = guts.html_page([refused, quals.OutputQuals.codex_week("OpenAI Codex", 35)], at=NOW).replace("</script>", """
          document.body.dataset.seen = JSON.stringify(Object.fromEntries([...document.querySelectorAll(".row")].map(
            row => [row.querySelector(".name").textContent, row.querySelector("[data-refresh]").disabled])));
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])),
                         {"Claude Fable": True, "Claude non-Fable": True, "Codex": False})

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
            return guts.merged(guts.merged(read, read), dataclasses.replace(self.DOWN, service=service), patient=True)
        looks = inspect_page([waits("OpenAI Codex", 5), waits("Codex Team", 20),
                              guts.Card("GitHub Copilot", guts.parse_copilot(quals.COPILOT_FIXTURE)[0], NOW)], """
          const style = e => getComputedStyle(e);
          document.body.style.color = 'var(--stale)';
          return Object.fromEntries([...document.querySelectorAll('.row')].map(row => [row.querySelector('.name').textContent, [
            style(row.querySelector('.refresh-btn svg')).animationName !== 'none',
            style(row.querySelector('.age')).color === style(document.body).color]]));
        """)
        self.assertEqual(looks, {"Codex": [True, False], "Team Codex": [True, True], "Copilot": [False, False]})

    def test_drawn_page_shows_what_was_recorded(self):
        """Replicata: Claude's week is 9% used, with Fable at 16%, and an Antigravity week ends in a day. Draw the
        dashboard then, and a day and an hour after that reset, when a new Antigravity week is running, and an hour
        after that one ends, when nobody has started another and Antigravity gives no reset time.
        Expectata: the non-Fable graph shows the 1% on its bar, and Antigravity's row counts from the later reset.
        Resultata if red: the graph shows the whole week's 9%, or the row loses its countdown or counts from an
        older reset."""
        hour = dt.timedelta(hours=1)
        first, second = NOW + 24 * hour, NOW + 192 * hour
        with Home().env(), mock.patch.object(guts, "now") as clock:
            for at, used, reset in ((NOW, 30, first), (first + 25 * hour, 30, second), (second + hour, 0, None)):
                clock.return_value = at
                page = guts.draw_dashboard([quals.OutputQuals.claude_card("Claude plan", 9, 16), guts.Card("Antigravity", [
                    guts.Window("Gemini Models weekly", used, reset, duration_s=604800, group="Gemini Models")], at)])
        rows = quals.OutputQuals.rows(page)
        shown = json.loads(html.unescape(re.search(r'data-values="([^"]*)"', rows[quals.NON_FABLE])[1]))
        self.assertEqual([pct for _, pct in shown], ["1.0%"])
        self.assertIn(f'data-resets-at="{int(second.timestamp() * 1000)}"', rows["Gemini"])

    def test_unused_half_counts_from_the_same_moment(self):
        """Replicata: use both halves of a Claude week until its reset. In the next week use everything but Fable, or only
        Fable, for three days. Then Claude starts the week over early, and nobody starts the next one.
        Expectata: both of the account's bars count from the first reading of the new week.
        Resultata if red: the bar that wasn't used counts from the reset of three days before, and sorts to the top."""
        hour = dt.timedelta(hours=1)
        for first, later in (0, 0), (10, 40):
            with self.subTest(fable=later), Home().env(), mock.patch.object(guts, "now") as clock:
                for hours, used, fable, reset in ((0, 30, 20, 84), (90, 5, first, 252), (160, 20, later, 252),
                                                  (162, 0, 0, None), (170, 0, 0, None)):
                    clock.return_value = NOW + hours * hour
                    card = quals.OutputQuals.claude_card("Claude plan", used, fable)
                    page = guts.draw_dashboard([dataclasses.replace(card, as_of=clock.return_value, windows=[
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
            return guts.Card("OpenAI Codex", [guts.Window("5h", 30, NOW + burst * hour + by, 5 * 3600, burst=True),
                                              guts.Window("168h", 35, NOW + 80 * hour + by, 7 * 86400)], NOW)

        replies, seen = iter([reading(1), reading(-2), reading(0, burst=7)]), []
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW), \
                mock.patch.object(guts, "readers", return_value={"OpenAI Codex": lambda: next(replies)}):
            handler = golemetry.make_handler([reading(0)], NOW)
            for _ in range(3):
                quals.OutputQuals.send_bytes(handler, b"POST /refresh/OpenAI%20Codex HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                seen.append([(guts.epoch(int(ms) / 1000) - NOW) / hour for ms in re.findall(r'data-resets-at="([0-9]+)"', page)])
        self.assertEqual(seen, [[80, 2], [80, 2], [80, 7]])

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
        with Home().env(), mock.patch.object(guts, "now", return_value=NOW), \
                mock.patch.object(guts, "readers", return_value={"Claude Duet": guts.duet_card, "OpenAI Codex": lambda: codex(36)}):
            handler = golemetry.make_handler([codex(35)], NOW)
            shown = []
            for service in ("Claude Duet", "OpenAI Codex"):
                code = quals.OutputQuals.send_bytes(handler, f"POST {guts.refresh_path(service)} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())[0]
                page = quals.OutputQuals.send_bytes(handler, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
                shown.append((code, re.search(r">(\d+%)<", quals.OutputQuals.rows(page)["Codex"])[1]))
        self.assertEqual(shown, [(204, "35%"), (204, "36%")])

    def test_mixed_refresh_outcomes(self):
        """Replicata: two simultaneous refreshes succeed for just one account.
        Expectata: reload to show the successful update, retaining the other account's error.
        Resultata if red: either the new numbers or the error disappears."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in guts.CODEX_LOGINS]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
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
        cards = [quals.OutputQuals.codex_week(name, 35) for name in guts.CODEX_LOGINS]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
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
        """Replicata: save guts.py while a tab is open. Do it again while the Duet entry is open in the tab, and with a
        server that answers the tab's question with an error.
        Expectata: the first tab reloads within seconds, once. The other two stay as they are.
        Resultata if red: a change needs a reload by hand, or takes away what is being typed, or the tab reloads forever."""
        for entry, status, loads in ((False, 200, 2), (True, 200, 1), (False, 500, 1)):
            with self.subTest(entry=entry, status=status):
                page = guts.html_page([guts.Card("Claude Duet", [], NOW, error="x")], at=NOW).replace("</script>", f"""
                  const loads = 1 + (history.state?.loads ?? 0);
                  history.replaceState({{...history.state, loads}}, "");
                  document.body.dataset.loads = loads;
                  window.fetch = async () => new Response(loads === 1 ? "newer" : "{guts.edition()}", {{status: {status}}});
                  if ({json.dumps(entry)}) document.querySelector(".duet-btn").click();
                </script>""")
                _, dom = quals.browser_session(page, NOW, 7)
                self.assertIn(f'data-loads="{loads}"', dom)

    def test_duet_error_survives_parallel_refresh(self):
        """Replicata: submit an incomplete Duet amount and simultaneously refresh Codex.
        Expectata: the incorrect value remains available for correction.
        Resultata if red: the successful response reloads away the input."""
        cards = [quals.OutputQuals.codex_week("Codex Team", 20), guts.Card("Claude Duet", [], NOW, error="x")]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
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

    def test_refused_duet_amount_says_why(self):
        """Replicata: click the Duet percentage, type "47/" and press Enter. The server refuses that. Move the mouse across a name.
        Click into the entry. Select its text with the mouse, and let go beside it. Press Escape. Do it again with "600/0" and with
        nothing.
        Expectata: a tooltip has the server's reason, which names what is wrong, until the entry closes. The mouse over the entry
        is that for text.
        Resultata if red: a red border is all there is, or the tooltip has the source of a web page (seen Dec 24)."""
        plain = guts.html_page

        def typing(amount):
            def page(*args, **kwargs):
                return quals.freeze_clock(plain(*args, **kwargs).replace("</script>", """
                  const tip = document.getElementById("tip"), seen = [], look = () => seen.push(tip.checkVisibility() && tip.textContent);
                  document.querySelector(".duet-btn").click();
                  const input = document.querySelector(".duet-input"), press = key => input.dispatchEvent(new KeyboardEvent("keydown", {key}));
                  input.value = %s;
                  look();
                  press("Enter");
                  setTimeout(() => {
                    look();
                    for (const type of ["pointerenter", "pointerleave"])
                      document.querySelector(".name").dispatchEvent(new PointerEvent(type, {pointerType: "mouse"}));
                    look();
                    // A click goes to what the places of its press and of its release have in common.
                    for (const clicked of [input, input.parentElement]) {
                      clicked.click();
                      look();
                    }
                    seen.push(getComputedStyle(input).cursor);
                    press("Escape");
                    look();
                    document.body.dataset.seen = JSON.stringify([...seen, document.contains(input)]);
                  }, 10000);
                </script>""" % json.dumps(amount)), NOW)
            return page
        for amount, wrong in (("47/", "47/"), ("600/0", "600"), ("", "0")):
            with self.subTest(amount), Home().env(), mock.patch.object(guts, "now", return_value=NOW), \
                    mock.patch.object(guts, "readers", return_value={"Claude Duet": guts.duet_card}), mock.patch.object(guts, "html_page", typing(amount)):
                with quals.serving(golemetry.make_handler([guts.duet_card()], NOW)) as url:
                    dom = quals.chrome_dom(url, seconds=11)
                before, reason, *still, cursor, closed, left = json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1]))
                self.assertEqual((before, still, cursor, closed, left), (False, [reason] * 3, "text", False, False))
                self.assertIn(wrong, reason)
                self.assertNotIn("<", reason)

    def test_failed_refresh_leaves_the_reason_for_a_refused_amount(self):
        """Replicata: click Codex's refresh icon. While the answer takes its time, enter a Duet amount that is refused. Then the
        refresh fails, too.
        Expectata: the tooltip goes on saying what is wrong with the amount.
        Resultata if red: it suddenly talks about Codex, and the entry is still open without a reason."""
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 35),
                 guts.Card("Claude Duet", [guts.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
          const tip = document.getElementById("tip"), seen = [];
          window.fetch = path => new Promise(done => setTimeout(() => done(new Response(path, {status: 500})), path === "/duet" ? 50 : 500));
          document.querySelector(".row:not(:has(.duet-btn)) [data-refresh]").click();
          document.querySelector(".duet-btn").click();
          document.querySelector(".duet-input").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter"}));
          for (const ms of [300, 1000]) setTimeout(() => {
            seen.push([document.querySelectorAll(".is-refresh-error").length, tip.checkVisibility() && tip.textContent]);
            document.body.dataset.seen = JSON.stringify(seen);
          }, ms);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 2)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])), [[0, "/duet"], [1, "/duet"]])

    def test_second_enter_sends_nothing(self):
        """Replicata: click the Duet percentage and press Enter twice, quickly.
        Expectata: one request. Resultata if red: the amount is sent twice."""
        page = guts.html_page([guts.Card("Claude Duet", [], NOW, error="x")], at=NOW).replace("</script>", """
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
        card = guts.Card("Claude Duet", [guts.Window("credit", 43.9, None, edit_value="219.50/500")], NOW)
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
        cards = [quals.OutputQuals.codex_week("Codex Team", 20), guts.Card("Claude Duet", [], NOW, error="x")]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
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
        card = guts.Card("OpenAI Codex", [guts.Window("168h", 20, reset, duration_s=7 * 86400)], NOW)
        page = guts.html_page([card], at=NOW, active={"OpenAI Codex"})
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
        want_before = f'1s {guts.L["reset_suffix"]}'.strip()
        want_after = f'−1s {guts.L["idle_suffix"]}'.strip()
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
        guts.configure_accounts(**settings, prefer_fable=False)
        self.addCleanup(guts.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        name = "firstname.lastname@university.example.edu's Organization"
        card = dataclasses.replace(quals.OutputQuals.claude_card("Claude plan", 10, 16), account_name=name)
        page = guts.html_page([card], at=NOW, waste={"Claude plan": {"seven_day": {int(NOW.timestamp() // 86400): 20.0}}})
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
        return [guts.Card("Antigravity", guts.parse_antigravity(AGY_FIXTURE)[0], NOW),
                guts.Card("OpenAI Codex", guts.parse_codex(quals.CODEX_FIXTURE)[0], NOW)]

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

    def test_ringing_alarm_covers_no_row(self):
        """Replicata: set an alarm on a countdown and wait until it goes off, in a wide window and on a phone.
        Expectata: the notice is above the first row.
        Resultata if red: it hides the numbers that somebody looks for when an alarm goes off."""
        gaps = inspect_window(guts.html_page(self.cards(), at=NOW), """
          doc.querySelector('.reset').click();
          return [1280, 390].map(width => {
            at(width, 800, 30 * 86400);
            const [notice, row] = ['.alarms button', '.row'].map(s => doc.querySelector(s).getBoundingClientRect());
            return [notice.height > 0, row.top - notice.bottom];
          });
        """)
        for rings, gap in gaps:
            self.assertTrue(rings)
            self.assertGreaterEqual(gap, 0)

    def test_bell_has_the_color_of_the_digits(self):
        """Replicata: set an alarm on the countdown of a week that is 98% used and on that of one that is 4% used. Do it again with
        a high-contrast theme.
        Expectata: each bell has the color that a digit has in its place: that of text on the fill, or beside it.
        Resultata if red: a black bell beside white digits, or none that anyone can see."""
        cards = [quals.OutputQuals.codex_week("OpenAI Codex", 98), quals.OutputQuals.codex_week("Codex Team", 4)]
        for theme in ([], [quals.HIGH_CONTRAST]):
            with self.subTest(theme):
                labels = inspect_window(guts.html_page(cards, at=NOW), """
                  return Array.from(doc.querySelectorAll('.reset'), label => {
                    label.click();
                    const digits = view.getComputedStyle(label), bell = view.getComputedStyle(label, '::before');
                    return [label.ariaPressed, digits.backgroundImage === bell.backgroundImage, bell.backgroundClip,
                            Math.abs(parseFloat(bell.width) - label.offsetWidth) < 1, bell.maskImage !== 'none'];
                  });
                """, *theme)
                self.assertEqual(labels, [["true", True, "border-box", True, True]] * 2)

    def test_bell_is_beside_the_digits(self):
        """Replicata: set the alarms of both countdowns on a row, in a wide window and on a phone.
        Expectata: each bell is whole and to the left of its countdown's digits.
        Resultata if red: a bell covers a digit, or only a part of it can be seen."""
        card = guts.Card("Claude plan", guts.parse_claude(CLAUDE_FIXTURE)[0], NOW)
        bells = inspect_window(guts.html_page([card], at=NOW), """
          const clocks = ['.burst', '.reset'].map(s => doc.querySelector(s));
          clocks.forEach(clock => clock.click());
          return [1280, 390].flatMap(width => {
            at(width, 800);
            return clocks.map(clock => {
              const box = clock.getBoundingClientRect(), digits = clock.querySelector('time').getBoundingClientRect();
              const {maskPosition, maskSize} = view.getComputedStyle(clock, '::before'), size = parseFloat(maskSize);
              const [x, y] = maskPosition.split(' ').map((at, i) => parseFloat(at) * (at.endsWith('%') ? ([box.width, box.height][i] - size) / 100 : 1));
              return [clock.ariaPressed, 0 <= x, x + size <= digits.left - box.left, 0 <= y, y + size <= box.height];
            });
          });
        """)
        self.assertEqual(bells, [["true", True, True, True, True]] * 4)

    def test_alarm_outlasts_a_missing_percentage(self):
        """Replicata: Antigravity gives the end of its five hours, but no percentage. Set an alarm for that moment. The next
        reading has the percentage, too.
        Expectata: the bell is still on.
        Resultata if red: the bell is gone, but the alarm goes off, and no click can cancel it."""
        def page(pct, state):
            short = guts.Window("Gemini Models 5h", pct, NOW + dt.timedelta(hours=3), 5 * 3600, burst=True, group="Gemini Models")
            week = guts.Window("Gemini Models weekly", 20, NOW + dt.timedelta(hours=60), 7 * 86400, group="Gemini Models")
            return guts.html_page([guts.Card("Antigravity", [short, week], NOW)], at=NOW).replace(
                "<script>", f"<script>history.replaceState({state}, '');")
        read = "<output></output><script>const thin = document.querySelector('.burst'); %s; " \
               "document.querySelector('output').textContent = JSON.stringify([thin.ariaPressed, history.state]);</script>"
        shown = lambda dom: json.loads(html.unescape(re.search(r"<output>(.*?)</output>", dom)[1]))
        first, state = shown(browser_dom(page(None, "null"), NOW, read % "thin.click()"))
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
        """Replicata: drag a row by its name onto the next row and let go. Drag the row that is first now only to the near half of
        the next one, then down and back into its own row, and then sideways off its name. Click a name with a hand that shakes by
        one pixel. Click it again like that. Click it twice with a calm hand. (Firefox ends every drag with a click, Chrome those
        that leave the row where it is.)
        Expectata: no tooltip after the drags. Each first click shows the name's tooltip and each second one hides it. The name
        that is dragged gets the pointer's movements wherever the pointer goes.
        Resultata if red: after every drag a tooltip covers part of a neighboring row until the next click, or
        clicks on a name do nothing, or a row stops following the pointer once that has left its name."""
        page = guts.html_page(self.cards(), at=NOW).replace("</body>", """<output></output><script type="module">
          const tip = document.getElementById('tip'), rows = () => [...document.querySelectorAll('.row')], seen = [];
          let held = [];
          Element.prototype.setPointerCapture = function(id) { held.push([this, id]); };
          async function press(path) {
            const grip = rows()[0].querySelector('.name'), top = grip.getBoundingClientRect().top;
            const point = (type, clientY, clientX = 0) => grip.dispatchEvent(new PointerEvent(type, {bubbles: true, pointerId: 7, clientX, clientY}));
            held = [];
            point('pointerdown', top);
            grip.focus();
            for (const to of path(top)) point('pointermove', ...to);
            point('pointerup', top);
            grip.click();
            await new Promise(done => setTimeout(done));
            seen.push([tip.hidden, held.length === 1 && held[0][0] === grip && held[0][1] === 7]);
          }
          const [own, next] = [0, 1].map(i => () => rows()[i].getBoundingClientRect());
          await press(() => [[next().bottom - 1]]);
          await press(() => [[next().top + 1]]);
          await press(() => [[next().bottom - 1], [own().bottom - 1]]);
          await press(top => [[top + 1, rows()[0].querySelector('.name').getBoundingClientRect().right + 1]]);
          for (const hand of [top => [[top + 1]], top => [[top + 1]], () => [], () => []]) await press(hand);
          document.querySelector('output').textContent = JSON.stringify(seen);
        </script></body>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertEqual(json.loads(re.search("<output>(.*?)</output>", dom)[1]), [[True, True]] * 4 + [[False, True], [True, True]] * 2)

    def test_reload_during_a_drag_waits_for_its_end(self):
        """Replicata: grab the first of two rows. While it is held, a refresh finishes, or, on the public page, the five
        minutes until the next reload are over. Then drop it below the other one.
        Expectata: the page reloads after the drop, with the rows in their new order.
        Resultata if red: the reload ends the drag, and the row is back where it was."""
        cards = [quals.OutputQuals.codex_week(name, 35) for name in guts.CODEX_LOGINS]
        for options in {}, dict(public_url="https://example.org/"):
            with mock.patch.object(guts, "POLL_S", 1):  # instead of five minutes
                page = guts.html_page(cards, at=NOW, **options)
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

    def test_press_on_the_large_bar_is_not_for_the_five_hours(self):
        """Replicata: move the mouse down the right end of a row, from its thin bar to its large one, in a wide window and on a phone.
        Expectata: a click is for the five hours up to the edge of the large bar, and from there on for the large bar's countdown.
        Resultata if red: a click on a countdown sets the alarm of the other one, or none."""
        self.assertEqual(inspect_window(guts.html_page(self.cards(), at=NOW), """
          return [1280, 390].map(width => {
            at(width, 800);
            const {right, top} = doc.querySelector('.row:has(.burst time) .clip').getBoundingClientRect();
            return [-.5, .5].map(y => doc.elementFromPoint(right - 10, top + y).closest('.burst, .reset')?.className);
          });
        """), [["burst", "reset"]] * 2)

    def test_unit_of_a_countdown_can_be_pressed(self):
        """Replicata: press on the letter behind one of a countdown's numbers, and let go after the next second has begun.
        Expectata: what was pressed is still on the page at the release. (A browser drops the click otherwise.)
        Resultata if red: a slow click on a digit sets the alarm, one on a letter doesn't."""
        gone = inspect_window(guts.html_page(self.cards(), at=NOW), """
          at(1280, 800);
          const pressed = Array.from(doc.querySelectorAll('.reset small, .burst small'), unit => {
            const {left, right, top, bottom} = unit.getBoundingClientRect();
            return doc.elementFromPoint((left + right) / 2, (top + bottom) / 2);
          });
          at(1280, 800, 1);
          return [pressed.length > 4, pressed.filter(e => !e.isConnected || !e.closest('.reset, .burst')).map(e => e.outerHTML)];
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

    def test_drop_where_the_row_already_is_changes_nothing(self):
        """Replicata: the rows are sorted by urgency. Drag the second of three to the near half of the row above it, to the near half
        of the one below it, and to both halves of its own place, and let go each time. Then drag it to the far half of the row above.
        Expectata: a line shows where the row would go, and there is none at the first four places. The rows are sorted by urgency
        until the last drop.
        Resultata if red: a drag that was given up fixes the order, and the most urgent row is no longer at the top."""
        looks = inspect_page(self.cards(), """
          const rows = () => [...document.querySelectorAll('.row')], mine = rows()[1], grip = mine.querySelector('.name');
          const ends = row => (({top, bottom}) => [top + 1, bottom - 1])(row.getBoundingClientRect());
          Element.prototype.setPointerCapture = () => {};
          const point = (type, clientY) => grip.dispatchEvent(new PointerEvent(type, {clientY, button: 0}));
          const [[far, near], own, [below]] = rows().map(ends);
          return [near, below, ...own, far].map(clientY => {
            point('pointerdown', own[0]);
            point('pointermove', clientY);
            const lines = document.querySelectorAll('.drop-before, .drop-after').length;
            point('pointerup', clientY);
            return [lines, rows().indexOf(mine), document.querySelector('[data-sort=urgency]').ariaPressed];
          });
        """)
        self.assertEqual(looks, [*[[0, 1, "true"]] * 4, [1, 0, "false"]])

    def test_line_of_a_drag_is_in_front_of_both_rows(self):
        """Replicata: Codex is signed in to the account of the last of three rows, so that row has a color. Drag the first row to the
        lower half of the second.
        Expectata: the line that shows where the row would go is as thick there as between two other rows.
        Resultata if red: the color of the last row covers half of the line."""
        cards = [quals.OutputQuals.codex_week(service, used) for service, used in (("OpenAI Codex", 20), ("Codex Team", 90))]
        cards.append(guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 1, NOW + dt.timedelta(days=9), 31 * 86400)], NOW))
        self.assertEqual(inspect_window(guts.html_page(cards, at=NOW, active={"Codex Team"}), """
          at(1280, 800);
          const [first, second, last] = doc.querySelectorAll('.row'), grip = first.querySelector('.name'), {left, bottom} = second.getBoundingClientRect();
          view.Element.prototype.setPointerCapture = () => {};
          const point = (type, clientY) => grip.dispatchEvent(new view.PointerEvent(type, {clientY, button: 0}));
          point('pointerdown', first.getBoundingClientRect().top + 1);
          point('pointermove', bottom - 1);
          return [last.classList.contains('is-active'), ...[-.5, .5].map(y => doc.elementFromPoint(left + 300, bottom + y) === second)];
        """), [True, True, True])

    def test_row_without_a_place_in_the_chosen_order_comes_last(self):
        """Replicata: sort by the countdown of the five-hour limits. One row has no such limit. Then drag the rows into another
        order, and add an account in the settings.
        Expectata: the row without that countdown comes last, and so does the new account's row.
        Resultata if red: they are in the middle, or in front."""
        cards = [quals.OutputQuals.codex_week("Codex Team", 35), *self.cards()]
        page = guts.html_page(cards, at=NOW).replace("</script>", """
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
    """The settings say whether to keep Fable's use apart from the other Claude models': prefer_fable."""

    @staticmethod
    @contextlib.contextmanager
    def prefer_fable(preference):
        guts.configure_accounts(**quals.ACCOUNTS, prefer_fable=preference)
        try:
            yield
        finally:
            guts.configure_accounts(**quals.ACCOUNTS, prefer_fable=True)

    def test_no_separate_fable_bar_unless_fable_is_preferred(self):
        """Replicata: set prefer_fable to false. Team's week is 75.2% used, with Fable at 40% of its limit, and
        the other Claude login can't be read.
        Expectata: one bar per Claude account, named for the account alone. Team's is at 75.2%, with no bracket.
        Resultata if red: the page still steers by a Fable quota that nobody is saving."""
        team = quals.OutputQuals.claude_card("Claude Team", 75.2, 40)
        with self.prefer_fable(False):
            rows = quals.OutputQuals.rows(guts.html_page([team, guts.Card("Claude plan", [], NOW, error="HTTP 401")], at=NOW))
        self.assertEqual(set(rows), {"Team", "Claude"})
        self.assertIn(">75.2%<", rows["Team"])
        self.assertNotIn("is-exhausted", rows["Team"])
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
                card = quals.OutputQuals.claude_card("Claude Team", total, fable)
                card.as_of += dt.timedelta(minutes=minutes)
                with self.prefer_fable(False):
                    pooled = points(guts.draw_dashboard([card]))
            with self.prefer_fable(True):
                split = points(guts.draw_dashboard([card]))
            with self.prefer_fable(False):
                self.assertEqual(points(guts.draw_dashboard([card])), pooled)
        self.assertEqual(pooled, {"Team": 3})
        self.assertEqual(split, {"Team Fable": 3, "Team non-Fable": 3})


class WasteQuals(unittest.TestCase):
    """The foot of the page shows how much quota has gone to waste, in weeks of quota: 1 is a whole weekly bar."""
    HOUR = dt.timedelta(hours=1)
    WEEK = 168 * HOUR

    def foot(self, *steps, prefer_fable=False, between=lambda db: None):
        """The total and each account's part of it on the page, after one reading for each of `steps`: the hours since
        NOW, and the cards read then. `between` can change the history before the last one."""
        guts.configure_accounts(**quals.ACCOUNTS, prefer_fable=prefer_fable)
        self.addCleanup(guts.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        with Home().env(), mock.patch.object(guts, "now") as clock:
            for i, (hours, cards) in enumerate(steps, 1):
                clock.return_value = NOW + hours * self.HOUR
                if i == len(steps):
                    with contextlib.closing(sqlite3.connect(Path(guts.data_dir(), "history.sqlite"))) as db, db:
                        between(db)
                self.page = guts.draw_dashboard([dataclasses.replace(card, as_of=clock.return_value) for card in cards])
        self.assertIn('<section class="trend waste"', self.page)
        foot = self.page.split('<section class="trend waste"')[1].split("</section>")[0]
        text = lambda markup: html.unescape(re.sub("<[^>]+>", "", markup)).strip()
        parts = [reversed(text(item).split(" ", 1)) for item in re.findall(r"<li.*?</li>", foot, re.S)]
        # A number and its unit.
        total = text(re.search(r'class="waste-total".*?</div>', "<div " + foot, re.S)[0].split(">", 1)[1])
        number = total.split()[0]
        self.assertEqual(total, guts.L["weeks"].format(number))
        return number, dict(parts)

    @classmethod
    def codex(cls, used, reset):
        """The personal Codex account at `used` percent of a week that ends `reset` hours after NOW, or that hasn't started."""
        ends = None if reset is None else NOW + reset * cls.HOUR
        return guts.Card("OpenAI Codex", [guts.Window("168h", used, ends, 7 * 86400)], NOW)

    def test_what_is_left_at_a_reset_is_wasted(self):
        """Replicata: Codex's week ends at 70%, the next one at 100%, and the one after that at 95%.
        Expectata: 0.35 weeks of quota went to waste. Redrawing the page doesn't change that.
        Resultata if red: the graph shows something else than what the bars had left when they started over."""
        weeks = [(1, [self.codex(70, 2)]), (3, [self.codex(0, 170)]), (169, [self.codex(100, 170)]),
                 (171, [self.codex(4, 338)]), (337, [self.codex(95, 338)]), (339, [self.codex(0, 506)])]
        self.assertEqual(self.foot(*weeks, weeks[-1], weeks[-1]), ("0.35", {"Codex": "0.35"}))

    def test_reading_without_its_reset_wastes_nothing(self):
        """Replicata: Codex has used 20% five days into its week. One reply lacks the reset time, the next one has it again.
        The week ends at 20%.
        Expectata: 0.8 weeks of quota went to waste, all of it when the week ended.
        Resultata if red: a gap in one reply counts as days of quota lost, for good."""
        steps = [(120, [self.codex(20, 168)]), (121, [self.codex(20, None)]), (122, [self.codex(20, 168)]), (169, [self.codex(0, 336)])]
        self.assertEqual([self.foot(*steps[:n])[0] for n in (3, 4)], ["0.00", "0.80"])

    def test_quota_that_nobody_starts_is_wasted(self):
        """Replicata: Codex's week ends at 100%. Nobody uses Codex for the next 42 hours, so its next week doesn't
        start. Then somebody does. Later the same happens again, and that time the week still hasn't started.
        Expectata: a quarter of a week's quota went to waste the first time. The second time it grows by the hour.
        Resultata if red: the most complete waste of all isn't counted."""
        used_up = [(1, [self.codex(100, 2)]), (3, [self.codex(0, None)]), (43.9, [self.codex(0, None)]), (44, [self.codex(1, 212)])]
        self.assertEqual(self.foot(*used_up), ("0.25", {"Codex": "0.25"}))
        again = [*used_up, (211, [self.codex(100, 212)]), (213, [self.codex(0, None)]), (212 + 84, [self.codex(0, None)])]
        self.assertEqual(self.foot(*again), ("0.75", {"Codex": "0.75"}))

    def test_early_reset_wastes_no_more_than_the_time_that_passed(self):
        """Replicata: OpenAI resets everybody's Codex halfway through a week. One account had used 60% of its week, the
        other 20%.
        Expectata: the first wasted nothing, because half a week has passed and it used more than half a week's quota.
        The second wasted 0.3 weeks of quota.
        Resultata if red: a gift of a new week counts as a loss of the old one."""
        def both(first, second, reset):
            return [self.codex(first, reset), dataclasses.replace(self.codex(second, reset), service="Codex Team")]
        total, parts = self.foot((0, both(0, 0, 168)), (83, both(60, 20, 168)), (84, both(0, 0, 252)))
        self.assertEqual((total, parts), ("0.30", {"Codex": "0.00", "Team Codex": "0.30"}))

    def test_only_quota_that_expires_is_counted(self):
        """Replicata: Claude's five hours are over three times with little used, while its week goes on. Codex's reset
        time wobbles by a second. Duet's budget has no reset.
        Expectata: nothing has gone to waste, and Duet isn't listed.
        Resultata if red: every unused five hours count as much as a week, or a budget without an end counts as safe."""
        def cards(hours):
            burst = guts.Window("five_hour", 3, NOW + (hours // 5 * 5 + 5) * self.HOUR, 5 * 3600, burst=True)
            wobble = dt.timedelta(seconds=hours % 3)
            claude = quals.OutputQuals.claude_card("Claude plan", 30, 10)
            codex = self.codex(0, 160)
            codex.windows[0].resets_at += wobble
            return [dataclasses.replace(claude, windows=[burst, *claude.windows]), codex,
                    guts.Card("Claude Duet", [guts.Window("credit", 11, None)], NOW)]
        self.assertEqual(self.foot(*((hours, cards(hours)) for hours in range(0, 17, 2))),
                         ("0.00", {"Claude": "0.00", "Codex": "0.00"}))

    def test_month_counts_as_its_weeks(self):
        """Replicata: January ends with 30% of Copilot's quota used, and February with none of it.
        Expectata: 7.1 weeks of quota went to waste: 70% of 31 days, and 28 days.
        Resultata if red: a month that expires counts no more than a week, or as much as the month after it."""
        february, march, april = (dt.datetime(2027, month, 1, tzinfo=NOW.tzinfo) for month in (2, 3, 4))
        def step(at, hours, used, ends):
            window = guts.Window("premium_interactions", used, ends, guts.month_duration_s(ends))
            return (at - NOW) / self.HOUR + hours, [guts.Card("GitHub Copilot", [window], NOW)]
        months = [step(february, -1, 30, february), step(february, 1, 0, march), step(march, -1, 0, march), step(march, 1, 0, april)]
        self.assertEqual(self.foot(*months), ("7.10", {"Copilot": "7.10"}))

    def test_waste_from_before_it_was_counted_in_weeks(self):
        """Replicata: Codex's week ended at 70% on Dec 23, 2026, when the history kept the waste of each day in percent of a
        bar. Start today's version on that history two days later.
        Expectata: 0.3 weeks of quota went to waste.
        Resultata if red: the total starts over, or 30% counts as 30 weeks."""
        def as_it_was(db):
            db.execute("CREATE TABLE waste (service TEXT, quota TEXT, day INTEGER, pct REAL, PRIMARY KEY (service, quota, day)) WITHOUT ROWID")
            db.execute("INSERT INTO waste SELECT service, quota, day, 100 * weeks FROM wasted")
            db.execute("DROP TABLE wasted")
        steps = [(1, [self.codex(70, 2)]), (3, [self.codex(0, 170)]), (51, [self.codex(40, 170)])]
        self.assertEqual(self.foot(*steps, between=as_it_was), ("0.30", {"Codex": "0.30"}))

    def test_waste_outlasts_a_failed_reading_and_a_change_of_preference(self):
        """Replicata: Team's week ends at 80%, with Fable at 100% of its limit. Then restart the dashboard while the Team
        account can't be read. Then set prefer_fable to true.
        Expectata: 0.2 weeks of Team's quota went to waste, each time.
        Resultata if red: the total drops when a login runs out, or depends on how the bars are divided."""
        def team(total, fable, hours):
            card = quals.OutputQuals.claude_card("Claude Team", total, fable)
            for w in card.windows:
                w.resets_at = NOW + hours * self.HOUR
            return card
        weeks = [(1, [team(80, 100, 2)]), (3, [team(0, 0, 170)])]
        failed = (4, [guts.Card("Claude Team", [], NOW, error="HTTP 401")])
        for steps, preference in ((weeks, False), ([*weeks, failed], False), (weeks, True), ([*weeks, failed], True)):
            with self.subTest(failed=len(steps) > 2, prefer_fable=preference):
                self.assertEqual(self.foot(*steps, prefer_fable=preference), ("0.20", {"Team": "0.20"}))

    def test_graph_shows_the_total_and_whose_it_is(self):
        """Replicata: over four weeks Team leaves 40% each time and Codex 10%. Open the page on a phone and slide a finger
        along the graph at the foot.
        Expectata: the graph rises from nothing to the total, by the label on its axis, and fills a good part of its height.
        The finger reads the date, with its year, and the total then. Each account's part has the color of that account's
        bar and is as large as the list says. The largest comes first in the list and is on top in the graph. No part covers
        another. Nothing sticks out of the foot except for half of the dot at the end of the line.
        Resultata if red: the graph can't be read, or blames the wrong account."""
        def cards(week, used):
            claude = quals.OutputQuals.claude_card("Claude Team", used * 60, 0)
            for w in claude.windows:
                w.resets_at = NOW + week * self.WEEK
            return [claude, self.codex(used * 90, week * 168)]
        steps = [step for week in range(1, 6) for step in ((week * 168 - 167, cards(week, 0)), (week * 168 - 1, cards(week, 1)))][:9]
        total, parts = self.foot(*steps)
        self.assertEqual((total, [*parts.items()]), ("2.00", [("Team", "1.60"), ("Codex", "0.40")]))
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
          // At the right end each part reaches from its own top down to that of the next one, and the last one to the bottom.
          const tops = [...foot.querySelectorAll('.area')].map(a => Math.min(
            ...Array.from(a.getAttribute('d').matchAll(/([0-9.]+),([0-9.]+)/g)).filter(m => Number(m[1]) > 99.99).map(m => Number(m[2]))));
          const heights = tops.map((top, i) => [(tops[i + 1] ?? 100) - top, top]);
          plot.scrollIntoView();
          const seen = heights.map(([height, top]) => [...foot.querySelectorAll('.area')].indexOf(document.elementsFromPoint(
            box.right - 3, plot.getBoundingClientRect().top + (top + height / 2) / 100 * box.height).find(e => e.matches('.area'))));
          // Where the line ends, in percent of the graph's height, and what that stands for by the label on the axis.
          const line = foot.querySelector('polyline').points, height = 100 - line.getItem(line.numberOfItems - 1).y;
          const labeled = 100 - parseFloat(plot.style.getPropertyValue('--top'));
          const axis = [height, height / labeled * parseFloat(plot.dataset.level.replaceAll(',', ''))];
          document.querySelector('output').textContent = JSON.stringify([axis, reads, heights, seen,
            ['.area', 'li'].map(part => [...foot.querySelectorAll(part)].map(e => color(e, '--accent'))),
            ['Team', 'Codex'].map(name => color([...document.querySelectorAll('.row')].find(r => r.querySelector('.name').textContent === name), '--accent')),
            foot.scrollWidth <= foot.clientWidth + foot.querySelector('.plot i').offsetWidth / 2]);
        </script>""")
        (height, end), reads, heights, seen, areas, rows, fits = json.loads(html.unescape(re.search("<output>(.*?)</output>", dom, re.S)[1]))
        self.assertAlmostEqual(end, 2, places=3)
        self.assertGreater(height, 40)
        self.assertEqual((reads[0][1], reads[-1][1]), ("0.00", "2.00"))
        self.assertIn(str(at.year), reads[-1][0])
        self.assertTrue(0 < float(reads[1][1]) < 2, reads)
        (team, top), (codex, below) = heights
        self.assertAlmostEqual(team / codex, 4, places=3)
        self.assertLess(top, below)
        self.assertEqual(seen, [0, 1])
        self.assertEqual(areas, [rows, rows])
        self.assertTrue(fits)

    def test_each_loss_is_a_step(self):
        """Replicata: Codex's week ends with 35% left, and a day later Team Codex's with 20% left. Open the page right after that
        and slide a finger along the graph at the foot.
        Expectata: the line and the colored parts under it stay level except for one step per loss. The finger reads the levels one
        after the other, with a single one for each time.
        Resultata if red: two sudden losses look like quota that leaked away over two days, or one moment has two totals."""
        def cards(first, second):
            return [self.codex(*first), dataclasses.replace(self.codex(*second), service="Codex Team")]
        steps = [(1, cards((65, 2), (80, 26))), (3, cards((0, 170), (80, 26))), (27, cards((0, 170), (0, 194)))]
        self.assertEqual(self.foot(*steps)[0], "0.55")
        lines, reads = json.loads(html.unescape(re.search("<output>(.*?)</output>", browser_dom(self.page, NOW + 27 * self.HOUR, """<output></output><script>
          const plot = document.querySelector('.waste .plot'), box = plot.getBoundingClientRect();
          const drawn = [...plot.querySelectorAll('svg > *')].filter(line => getComputedStyle(line).stroke !== 'none');
          const outlines = drawn.map(line => (line.getAttribute('d') ?? line.getAttribute('points')).match(/[0-9.]+/g).map(Number));
          const lines = outlines.map(d => d.flatMap((n, i) => i % 2 ? [[d[i - 1], n]] : []));
          const reads = Array.from({length: 41}, (_, i) => {
            plot.dispatchEvent(new PointerEvent('pointerdown', {pointerType: 'touch', clientX: box.left + i / 40 * box.width, bubbles: true}));
            return ['.callout-time', '.usage-key'].map(s => plot.querySelector(s).textContent);
          });
          document.querySelector('output').textContent = JSON.stringify([lines, reads]);
        </script>"""), re.S)[1]))
        self.assertEqual(len(lines), 3)
        for line in lines:
            for (x, y), (next_x, next_y) in itertools.pairwise(line):
                self.assertTrue(x == next_x or y == next_y, line)
        times, levels = zip(*dict.fromkeys(map(tuple, reads)))
        self.assertEqual(len(times), len({*times}))
        self.assertEqual([level for level, _ in itertools.groupby(levels)], ["0.00", "0.35", "0.55"])

    def test_day_of_a_loss_has_a_column(self):
        """Replicata: Codex's week ends with 35% left, and a day later Team Codex's with 20% left. Open the page an hour after that, at
        11:00 UTC.
        Expectata: in the graph at the foot, the line is as high as the total for the 11 hours that this day has lasted, and before that,
        as high as the first loss for a whole day.
        Resultata if red: what went to waste today is only a spike at the right edge."""
        cards = lambda first, second: [self.codex(*first), dataclasses.replace(self.codex(*second), service="Codex Team")]
        self.foot((1, cards((65, 2), (80, 26))), (3, cards((0, 170), (80, 26))), (27, cards((0, 170), (0, 194))))
        foot = self.page.split('<section class="trend waste"')[1]
        line = [tuple(map(float, point.split(","))) for point in re.search(r'class="strokes" d="M([^"]*)"', foot)[1].split()]
        level = {y: [x for x, height in line if height == y] for _, y in line}
        hours = {y: round((max(x) - min(x)) * 35 / 100, 3) for y, x in level.items()}
        self.assertEqual([hours[y] for y in sorted(hours)[:2]], [11, 24])

    def test_pointer_on_the_waste_reads_the_day_under_it(self):
        """Replicata: Codex's week ends with 35% left, and a day later Team Codex's with 20% left. Open the page half a day after that and
        slide a finger along the graph at the foot.
        Expectata: at each place it reads the total that is as high as the line there.
        Resultata if red: in half of a day's column, the number is that of the day before."""
        cards = lambda first, second: [self.codex(*first), dataclasses.replace(self.codex(*second), service="Codex Team")]
        self.foot((1, cards((65, 2), (80, 26))), (3, cards((0, 170), (80, 26))), (38, cards((0, 170), (0, 194))))
        level, top, line, reads = json.loads(html.unescape(re.search("<output>(.*?)</output>", browser_dom(self.page, NOW + 38 * self.HOUR, """<output></output><script>
          const plot = document.querySelector('.waste .plot'), box = plot.getBoundingClientRect();
          const line = plot.querySelector('.strokes').getAttribute('d').slice(1).split(' ').map(corner => corner.split(',').map(Number));
          const reads = Array.from({length: 40}, (_, i) => {
            const share = (i + .5) / 40;
            plot.dispatchEvent(new PointerEvent('pointerdown', {pointerType: 'touch', clientX: box.left + share * box.width, bubbles: true}));
            return [100 * share, Number(plot.querySelector('.usage-key').textContent)];
          });
          document.querySelector('output').textContent = JSON.stringify([
            Number(plot.dataset.level), parseFloat(plot.style.getPropertyValue('--top')), line, reads]);
        </script>"""), re.S)[1]))
        for share, read in reads:
            height = next(y for (x, y), (next_x, _) in itertools.pairwise(line) if x <= share < next_x)
            self.assertAlmostEqual(read, level * (100 - height) / (100 - top), places=2)
        self.assertEqual(len({read for _, read in reads}), 2)

    def test_scale_of_the_graph_is_beside_it(self):
        """Replicata: open the page after 40% of a week went to waste, in a wide window and on phones of all widths. Do it again
        before the dashboard has any accounts.
        Expectata: the two figures of the graph's scale are inside the window, left of the graph and right of the total and the list
        beside it. There is room between the two dates below it.
        Resultata if red: a figure can't be read on the total or on the colored parts of the graph, or two dates look like one."""
        self.foot((1, [self.codex(60, 2)]), (3, [self.codex(0, 170)]))
        filled = self.page
        self.foot((1, []))
        for page in (filled, self.page):
            for figures, graph, room, dates in inspect_window(page, """
              return [1280, 901, 390, 375, 374, 360, 359, 350, 344, 343, 320].map(width => {
                at(width, 1220);
                const plot = doc.querySelector('.waste .plot'), box = plot.getBoundingClientRect();
                const beside = ['.waste-total', '.waste ul'].map(s => doc.querySelector(s).getBoundingClientRect().right).filter(x => x < box.left);
                const figures = ['::before', '::after'].map(name => {
                  const {right, width} = view.getComputedStyle(plot, name), end = box.right - parseFloat(right);
                  return [end - parseFloat(width), end];
                });
                const dates = Array.from(doc.querySelectorAll('.waste .dates span'), date => date.getBoundingClientRect());
                return [figures, box.left, Math.max(0, ...beside), dates[1].left - dates[0].right];
              });
            """):
                for left, right in figures:
                    self.assertLess(left, right)
                    self.assertLessEqual(right, graph)
                    self.assertGreaterEqual(left, room)
                self.assertGreaterEqual(dates, 4)


class AccountQuals(unittest.TestCase):
    def test_provider_names_and_aliases(self):
        """Replicata: configure one dedicated login per provider, then give each a short name.
        Expectata: labels start with verified profile names. Overrides preserve login and history.
        Resultata if red: new users inherit somebody else's accounts or lose their graph on rename."""
        from pathlib import Path
        import runpy
        app = runpy.run_path(guts.SOURCE)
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
        app = runpy.run_path(guts.SOURCE)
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
        app = runpy.run_path(guts.SOURCE)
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
        app = runpy.run_path(guts.SOURCE)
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
        app = runpy.run_path(guts.SOURCE)
        with self.assertRaises(AssertionError):
            app["configure_accounts"](claude={"x": {"config_dir": ".a", "org": "a"}},
                                      codex={"x": {"home": ".b", "account": "b"}}, other=[], prefer_fable=True)
