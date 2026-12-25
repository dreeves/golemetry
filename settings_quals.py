"""Advanced settings: a form on the page, kept by the browser, which hands them to the server."""
import contextlib
import datetime as dt
import html
import io
import json
from pathlib import Path
import re
import runpy
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

import quals
import golemetry
import guts

HOME = {"config_dir": ".claude-home", "org": "org-home", "short": "Home"}
WORK = {"home": ".codex-work", "account": "acct-work", "short": "Work"}

# Stand-ins for the readers of the accounts. Like the real ones, they need an account's login. Then they succeed at once.
READERS = """
from quals import shared

def week(name, used):
    return Window(name, used, now() + dt.timedelta(days=3), 7 * 86400)

def claude_card(service):
    def read():
        assert CLAUDE_LOGINS[service].org == service
        return [week("seven_day", 30.0), week("Fable weekly", 40.0)], now()
    return make_card(service, read)

def codex_card(service):
    def read():
        assert CODEX_LOGINS[service].account == service
        return [week("168h", 5.0)], now()
    return make_card(service, read)

def copilot_card():
    return Card("GitHub Copilot", [week("premium_interactions", 7.0)], now())

plain_apply = apply_settings
def apply_settings(text):
    shared.told.append(text)
    plain_apply(text)
"""

# A stand-in for a slow service: see `polling`.
SLOW_COPILOT = """
def copilot_card():
    shared.asked.set()
    assert shared.answer.wait(20)
    return Card("GitHub Copilot", [week("premium_interactions", 7.0)], now())
"""

# Nothing can be drawn while the disk is full.
FULL_DISK = """
plain_draw = draw_dashboard
def draw_dashboard(*args, **kwargs):
    assert shared.room, "disk full"
    return plain_draw(*args, **kwargs)
"""

# A clock that is `shared.hours` late.
LATE = """
plain_now = now
def now():
    return plain_now() + dt.timedelta(hours=shared.hours)
"""

# A stand-in that finds no login in a folder with a typo in its name.
TYPO = """
plain_codex_card = codex_card
def codex_card(service):
    typo = CODEX_LOGINS[service].home == ".codex-wrok"
    return Card(service, [], now(), error="no login there") if typo else plain_codex_card(service)
"""


def settings(*, claude=(), codex=(), other=(), prefer_fable=False):
    return json.dumps(
        {"prefer_fable": prefer_fable, "other": list(other), "claude": list(claude), "codex": list(codex)}, ensure_ascii=False)


@contextlib.contextmanager
def started(extra="", before="", after=""):
    """A dashboard that has just started: its handler, its code's path, and `shared`, which each copy of the code that the
    server loads can use. `extra` is Python added to the code. The page runs the scripts `before` and `after` around its own."""
    # The settings that the server was told, how late its clock is, or the time if it stands still, whether the disk has room,
    # and for a slow service: that it was asked, and that it may answer.
    shared = SimpleNamespace(told=[], hours=0, clock=quals.NOW, room=True, asked=threading.Event(), answer=threading.Event())
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(quals, "shared", shared, create=True):
        path = Path(tmp, "guts.py")
        path.write_text(Path(guts.SOURCE).read_text(encoding="utf-8") + READERS + extra + f"""
plain_page = html_page
def html_page(*args, **kwargs):
    page = plain_page(*args, **kwargs).replace("</script></body>", {f"{{{after}}}"!r} + "</script></body>")
    return page.replace("<script>", {f"<script>{before}</script><script>"!r}, 1)
""", encoding="utf-8")
        app = SimpleNamespace(**runpy.run_path(str(path)))
        yield golemetry.make_handler(app=app), path, shared


@contextlib.contextmanager
def polling(handler, shared):
    """A poll that waits for a slow service until the block ends."""
    replies = []
    poll = threading.Thread(target=lambda: replies.append(request(handler, "POST /poll")))
    poll.start()
    try:
        assert shared.asked.wait(20)
        yield
    finally:
        shared.answer.set()
        poll.join()
    assert replies == [(204, "")], replies


def request(handler, line, body="", headers="X-Refresh: 1\r\n"):
    """The reply's status and words."""
    with contextlib.redirect_stderr(io.StringIO()):
        status, _, words = quals.OutputQuals().send(
            handler, f"{line} HTTP/1.0\r\n{headers}Content-Length: {len(body.encode())}\r\n\r\n{body}".encode())
    return status, words


def rows(handler):
    return quals.OutputQuals.rows(request(handler, "GET /")[1])


def browse(handler, seconds=5):
    """The page's DOM once a browser has had it open for `seconds`, and what its scripts passed to `see`."""
    with quals.serving(handler) as url:
        dom = quals.chrome_dom(url, f"--virtual-time-budget={seconds * 1000}")
    seen = re.search(r'<html [^>]*data-seen="([^"]*)"', dom)
    return dom, seen and json.loads(html.unescape(seen[1]))


# For the scripts of `started`: the form, typing into one of its entries, and its button.
FORM = """
  const form = document.querySelector("details.settings form");
  const type = (entry, text) => {
    entry.focus();
    entry.value = text;
    entry.dispatchEvent(new Event("input", {bubbles: true}));
    entry.dispatchEvent(new Event("change", {bubbles: true}));
  };
  const save = () => form.querySelector("button:default").click();
  const step = history.state?.step ?? 0;
  history.replaceState({...history.state, step: step + 1}, "");
  const see = seen => { document.documentElement.dataset.seen = JSON.stringify(seen); };
"""

# For the script before the page's own: the answer to sent settings takes five seconds.
SLOW = """
  const answered = window.fetch;
  window.fetch = async (path, options) => {
    const answer = await answered(path, options);
    if (path === "/settings") await new Promise(done => setTimeout(done, 5000));
    return answer;
  };
"""


class SettingsQuals(unittest.TestCase):
    def test_form_shows_what_is_in_force(self):
        """Replicata: the dashboard shows a Claude and a Codex account and Copilot, and Fable is the better model. One name
        has quotes and brackets in it. Scroll to the end of the page and open the last section.
        Expectata: it was closed, and nothing comes after it. Its form has each account's folder, id and short name, the
        answer about Fable, and which of the services with one account are on.
        Resultata if red: the settings are nowhere to be seen, or the form says something else than what the page goes
        by."""
        with started(after=FORM + """
          const section = form.closest("details"), before = section.open;
          section.open = true;
          const top = section.getBoundingClientRect().top;
          const later = [...document.querySelectorAll("main *")].filter(
            e => e.checkVisibility() && !section.contains(e) && !e.contains(section) && e.getBoundingClientRect().bottom > top);
          const values = name => [...form.elements[name].querySelectorAll("input")].filter(e => e.checkVisibility()).map(
            e => [e.name, e.value]);
          see([before, later.length, values("claude"), values("codex"), form.elements.prefer_fable.checked,
               [...form.querySelectorAll("[name=other]")].map(e => [e.value, e.checked])]);
        """) as (handler, _, shared):
            home = dict(HOME, short='<"Home">')
            self.assertEqual(request(handler, "POST /settings", settings(
                claude=[home], codex=[WORK], other=["GitHub Copilot"], prefer_fable=True)), (204, ""))
            request(handler, "POST /poll")
            _, (was_open, later, claude, codex, prefer_fable, other) = browse(handler, 1)
        self.assertEqual((was_open, later), (False, 0))
        self.assertEqual((dict(claude), dict(codex), prefer_fable), (home, WORK, True))
        self.assertEqual({k: v for k, v in other if v}, {"GitHub Copilot": True})
        self.assertEqual({k for k, _ in other}, guts.SINGLE_SERVICES)

    def test_browser_hands_its_settings_to_a_server_that_has_none(self):
        """Replicata: set up an account with an accent in its name, then restart the dashboard. It opens its page in the same
        browser.
        Expectata: within seconds the account's row is there with its percentage. The page sends the settings once.
        Resultata if red: the accounts have to be entered again after each restart, or the page keeps sending and
        reloading."""
        text = settings(codex=[dict(WORK, short="Zürich")])
        with started(before=f"localStorage.settings = {json.dumps(text)};") as (handler, _, shared):
            self.assertEqual(rows(handler), {})
            dom, _ = browse(handler)
        [(label, row)] = quals.OutputQuals.rows(dom).items()
        self.assertEqual((label, shared.told), ("Zürich", [text]))
        self.assertIn(">5%<", row)

    def test_readings_go_on_without_a_tab(self):
        """Replicata: start the dashboard, and close the browser as soon as it has handed over the settings. The first reading
        can't be drawn, because the disk is full. After that there is room. A minute after the next reading, refresh the
        account in a tab, and close that.
        Expectata: the terminal has the reason. The account is read five minutes after the failure, and again five minutes
        after the click.
        Resultata if red: whatever is used while nobody looks at the page counts as waste, for good. Or one failure ends the
        readings until the next restart, or brings one every few seconds. Or a click holds up the next one for minutes."""
        send, done, minute, seen = quals.OutputQuals.send_bytes, threading.Event(), dt.timedelta(minutes=1), []
        local = mock.Mock(serve_forever=lambda: self.assertTrue(done.wait(20)))

        def browser(url):
            body = settings(codex=[WORK]).encode()
            head = f"POST /settings HTTP/1.0\r\nX-Refresh: 1\r\nContent-Length: {len(body)}\r\n\r\n"
            self.assertEqual(send(local.RequestHandlerClass, head.encode() + body)[0], 204)

        def look():
            """Note the time of the reading that the page shows."""
            page = send(local.RequestHandlerClass, b"GET / HTTP/1.0\r\n\r\n")[2].decode()
            seen.extend({dt.datetime.fromtimestamp(int(ms) / 1000, dt.UTC)
                         for ms in re.findall(r'data-as-of="([0-9]+)"', page)}.difference(seen))

        def pause(seconds):
            """The server's waits are over at once, except on the clock."""
            look()
            shared.room = True
            over = shared.clock + dt.timedelta(seconds=seconds)
            if len(seen) == 1 and seen[0] + minute <= over:
                shared.clock = seen[0] + minute
                self.assertEqual(request(local.RequestHandlerClass, f"POST {guts.refresh_path('acct-work')}")[0], 204)
                look()
            shared.clock = over
            if over > quals.NOW + 13 * minute:
                done.set()
                raise SystemExit
        self.addCleanup(guts.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)
        guts.configure_accounts(claude={}, codex={}, other=[], prefer_fable=False)  # What a start has.
        with started(extra="""
def now():
    return shared.clock

plain_draw = draw_dashboard
def draw_dashboard(cards, **kwargs):
    assert shared.room or not any(card.windows for card in cards), "disk full"
    return plain_draw(cards, **kwargs)
""") as (_, path, shared), mock.patch.object(guts, "SOURCE", str(path)), mock.patch("webbrowser.open", side_effect=browser), \
                mock.patch.object(golemetry, "make_server", return_value=local), \
                mock.patch.object(golemetry, "time", mock.Mock(sleep=pause), create=True), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as terminal:
            shared.room = False
            self.assertEqual(golemetry.main([]), 0)
        self.assertEqual((terminal.getvalue().count("Traceback"), "disk full" in terminal.getvalue()), (1, True))
        self.assertEqual([(t - quals.NOW) // minute for t in seen], [5, 6, 11])

    def test_browser_without_settings_sends_none(self):
        """Replicata: restart the dashboard and open its page first in a browser that has no settings.
        Expectata: it sends none, and the page has no rows yet.
        Resultata if red: the server takes them for settings without accounts. Then the browser that has the accounts doesn't
        hand them over any more."""
        with started() as (handler, _, shared):
            dom, _ = browse(handler, 3)
        self.assertEqual((shared.told, quals.OutputQuals.rows(dom)), ([], {}))

    def test_look_from_another_browser_changes_nothing(self):
        """Replicata: the dashboard shows an account. Open its page in another browser, which has no settings, or older ones.
        Expectata: the row is there, and the page sends no settings.
        Resultata if red: a look from another browser takes the rows off the page, or two browsers undo each other's changes
        without end."""
        for before in "", f"localStorage.settings = {json.dumps(settings(claude=[HOME]))};":
            with self.subTest(before), started(before=before) as (handler, _, shared):
                request(handler, "POST /settings", settings(codex=[WORK]))
                request(handler, "POST /poll")
                dom, _ = browse(handler)
            self.assertEqual((list(quals.OutputQuals.rows(dom)), len(shared.told)), (["Work"], 1))

    def test_change_reaches_the_other_tab(self):
        """Replicata: the page is open in two tabs. Say in one of them that Fable is currently preferable, and save.
        Expectata: the other one shows it too.
        Resultata if red: it still has the old settings in its form. The next change made there takes this one back."""
        with started(after=FORM + """
          // A frame stands for the second tab.
          if (window !== window.top && step === 0) {
            form.elements.prefer_fable.click();
            save();
          }
          if (window === window.top && step === 0) {
            document.body.append(Object.assign(document.createElement("iframe"), {src: "/"}));
          }
          if (window === window.top && step === 1) see(form.elements.prefer_fable.checked);
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME]))
            request(handler, "POST /poll")
            _, preferred = browse(handler, 8)
        self.assertIs(preferred, True)

    def test_changed_setting_shows_and_is_kept(self):
        """Replicata: the page shows an account and Copilot. Open the section, say that Fable is currently preferable, and save.
        Expectata: the page shows a bar for Fable, and Copilot as before. The section is still open. The browser has the new
        settings for the next start.
        Resultata if red: the change doesn't show, is gone after a restart, or takes something else with it."""
        with started(after=FORM + """
          if (step === 0) {
            form.parentElement.open = true;
            form.elements.prefer_fable.click();
            save();
          } else see([form.parentElement.open, JSON.parse(localStorage.settings)]);
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME], other=["GitHub Copilot"]))
            request(handler, "POST /poll")
            self.assertEqual(set(rows(handler)), {"Home", "Copilot"})
            dom, (opened, kept) = browse(handler)
        self.assertEqual(set(quals.OutputQuals.rows(dom)), {"Home Fable", "Home non-Fable", "Copilot"})
        self.assertEqual((opened, kept), (True, json.loads(settings(claude=[HOME], other=["GitHub Copilot"], prefer_fable=True))))

    def test_slow_answer_doesnt_lose_the_settings(self):
        """Replicata: tick a box and save, and close the section while the answer is still on its way.
        Expectata: the browser has the new settings for the next start.
        Resultata if red: the page reloads before it has kept them. Everything looks right until the next restart."""
        with started(before=SLOW, after=FORM + """
          if (step === 0) {
            form.parentElement.open = true;
            form.elements.prefer_fable.click();
            save();
            form.parentElement.open = false;
          } else see(JSON.parse(localStorage.settings ?? null));
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME]))
            request(handler, "POST /poll")
            _, kept = browse(handler, 9)
        self.assertEqual(kept, json.loads(settings(claude=[HOME], prefer_fable=True)))

    def test_entry_typed_during_a_slow_answer_stays(self):
        """Replicata: tick a box, save, and type a new folder for an account while the answer is still on its way.
        Expectata: the entry stays, to be saved too. Resultata if red: the page reloads once the answer is there, and what was
        typed is gone."""
        with started(before=SLOW, after=FORM + """
          if (step === 0) {
            form.parentElement.open = true;
            form.elements.prefer_fable.click();
            save();
            type(form.elements.config_dir, ".claude-new");
          }
          setTimeout(() => see([JSON.parse(localStorage.settings ?? null), form.elements.config_dir.value]), 6500);
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME]))
            request(handler, "POST /poll")
            _, seen = browse(handler, 8)
        self.assertEqual(seen, [json.loads(settings(claude=[HOME], prefer_fable=True)), ".claude-new"])

    def test_accounts_added_and_removed_on_the_page(self):
        """Replicata: open the section, click + beside Codex and type the folder. Look up the id in another window, while the
        page gets a new reading of another row. Come back and enter the id. Click + beside Claude and enter an account there
        too. Save. Once the new rows are there, click × on the account that was there before, and save.
        Expectata: the page shows all three accounts, and at last only the new ones.
        Resultata if red: a reload throws away what was typed, the second + does nothing, or the server is told more than what
        was saved."""
        with started(after=FORM + """
          const add = (provider, entries) => {
            form.elements[provider].querySelector(".add").click();
            type(document.activeElement, entries[0]);
            setTimeout(() => type([...form.elements[provider].querySelectorAll("[required]")].at(-1), entries[1]), 1000);
          };
          const names = () => [...document.querySelectorAll(".row .name")].map(e => e.textContent).sort();
          if (step === 0) {
            form.closest("details").open = true;
            add("codex", [".codex-new", "acct-new"]);
            document.querySelector("[data-refresh]").click();
            setTimeout(() => add("claude", [".claude-new", "org-new"]), 1500);
            setTimeout(save, 3000);
          } else if (step === 1) {
            history.replaceState({...history.state, all: names()}, "");
            form.elements.codex.querySelector("div button").click();
            save();
          } else {
            see([history.state.all, names()]);
          }
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            request(handler, "POST /poll")
            _, (every, last) = browse(handler, 8)
        self.assertEqual((every, last), ([".claude-new", ".codex-new", "Work"], [".claude-new", ".codex-new"]))
        self.assertEqual(len(shared.told), 3)

    def test_edit_that_was_given_up_doesnt_stop_the_page(self):
        """Replicata: open the section, tick a box, and click a refresh button. Once its row has a new reading, close the
        section without saving.
        Expectata: within seconds the page shows the reading. The settings are as before.
        Resultata if red: the page waits for the next poll, or never reloads again. The refresh button turns all that
        time."""
        with started(after=FORM + """
          const section = form.closest("details");
          if (step === 0) {
            section.open = true;
            form.elements.prefer_fable.click();
            document.querySelector("[data-refresh]").click();
            setTimeout(() => { section.open = false; }, 1500);
          } else see(form.elements.prefer_fable.checked);
        """) as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            request(handler, "POST /poll")
            _, preferred = browse(handler)
        self.assertEqual((preferred, len(shared.told)), (False, 1))

    def test_polls_go_on_while_an_edit_waits(self):
        """Replicata: open the section, tick a box, and do something else for five minutes.
        Expectata: the page asks for a new poll. Resultata if red: the graphs get a gap."""
        card = guts.Card("Claude Duet", [], quals.NOW, error="x")
        page = guts.html_page([card], at=quals.NOW).replace("</script></body>", f"{{{FORM}" + """
          form.closest("details").open = true;
          form.elements.prefer_fable.click();
          const later = Date.now() + 300000;
          Date.now = () => later;
        }</script></body>""")
        self.assertEqual(quals.browser_session(page, quals.NOW, 3)[0], ["/poll"])

    def test_refused_setting_says_why_and_stays_on_the_page(self):
        """Replicata: change an account's folder to the one that Codex itself uses, ~/.codex, and save. Then let the page get
        a new reading.
        Expectata: the section says what is wrong and still has the entry, to be corrected. The browser keeps the settings it
        had.
        Resultata if red: the change is gone and nothing says why, or each later start is refused."""
        with started(before="localStorage.settings ??= " + json.dumps(settings(codex=[WORK])) + ";", after=FORM + """
          const section = form.closest("details");
          if (document.querySelector(".row .pct")?.textContent === "5%" && !history.state.typed) {
            history.replaceState({...history.state, typed: true}, "");
            section.open = true;
            type(form.elements.home, ".codex");
            save();
            setTimeout(() => document.querySelector("[data-refresh]").click(), 300);
            setTimeout(() => see([section.innerText, form.elements.home.value, JSON.parse(localStorage.settings)]), 1000);
          }
        """) as (handler, _, shared):
            dom, (said, entry, kept) = browse(handler)
        self.assertIn(guts.L["bad_folder"].format(folder=".codex"), said)
        self.assertEqual((entry, kept), (".codex", json.loads(settings(codex=[WORK]))))
        self.assertEqual(list(quals.OutputQuals.rows(dom)), ["Work"])

    def test_refusal_at_the_start_shows(self):
        """Replicata: the browser has settings that the server doesn't take, say from before an entry got another name. Start
        the dashboard.
        Expectata: the page says what is wrong, though the section is closed. The form in it has the browser's settings, to be
        corrected.
        Resultata if red: a page without rows, and nothing says why. Or the form is empty, and whoever saves it overwrites the
        only copy of the settings."""
        with started(before=f"localStorage.settings = {json.dumps(settings(codex=[dict(WORK, nickname='W')], other=['Antigravity']))};",
                     after=FORM + """
          setTimeout(() => see([form.parentElement.open, form.parentElement.innerText,
                                Object.fromEntries([...form.elements.codex.querySelectorAll("input")].map(e => [e.name, e.value])),
                                [...form.querySelectorAll("[name=other]:checked")].map(e => e.value)]), 2000);
        """) as (handler, _, shared):
            dom, (opened, said, account, other) = browse(handler)
        self.assertEqual((opened, quals.OutputQuals.rows(dom)), (False, {}))
        self.assertIn("nickname", said)
        self.assertEqual((account, other), (WORK, ["Antigravity"]))

    def test_saved_page_has_no_live_button(self):
        """Replicata: save the page and open it as a file, where there is no server to send settings to.
        Expectata: the button of the form is grayed out. Resultata if red: a click on it fails."""
        self.assertRegex(quals.browser_dom(guts.html_page([], at=quals.NOW), quals.NOW), r'<button class="save"[^>]* disabled')

    def test_wrong_settings_change_nothing(self):
        """Replicata: while the page shows two accounts, send settings with another answer about Fable and one thing wrong: a
        folder or an account is in them twice, a folder isn't directly in the home folder, an id was copied with a blank or is
        the name of another service, an entry or a service is unknown, or an answer is missing or in quotes. Send something that
        isn't JSON.
        Expectata: each is refused, and the reply says what is wrong. The page still has its rows, and they can still be read.
        Resultata if red: one slip takes the rows off the page, doubles them, or lets a switch park one account's login in
        the other's place."""
        def slip(**wrong):
            return settings(**{"claude": [HOME], "codex": [WORK], "prefer_fable": True} | wrong)

        wrong = [(".codex-work", slip(codex=[WORK, dict(WORK, account="acct-other")])),
                 ("acct-work", slip(codex=[WORK, dict(WORK, home=".codex-other")])),
                 (".codex-work", slip(claude=[dict(HOME, config_dir=".codex-work")])),
                 ("acct-work", slip(claude=[dict(HOME, org="acct-work")])),
                 ("work/.codex", slip(codex=[dict(WORK, home="work/.codex")])),
                 ("home", slip(codex=[dict(WORK, home="")])),
                 ("'acct-work '", slip(codex=[dict(WORK, account="acct-work ")])),
                 ("color", slip(codex=[dict(WORK, color="red")])),
                 ("Antigravity", slip(codex=[dict(WORK, account="Antigravity")])),
                 ("Gemini", slip(other=["Gemini"])),
                 ("other", slip().replace('"other": [], ', "")),
                 ("false", slip(prefer_fable="false")),
                 ("prefer_fable", slip().replace('"prefer_fable": true, ', "")),
                 ("theme", slip().replace("{", '{"theme": "dark", ', 1)),
                 ("JSON", "{")]
        with started() as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME], codex=[WORK]))
            request(handler, "POST /poll")
            for reason, text in wrong:
                with self.subTest(text):
                    before = request(handler, "GET /")
                    status, said = request(handler, "POST /settings", text)
                    self.assertEqual(status, 500)
                    self.assertIn(reason, said)
                    self.assertEqual(request(handler, "GET /"), before)
                    for service in "org-home", "acct-work":
                        self.assertEqual(request(handler, f"POST {guts.refresh_path(service)}")[0], 204)
                    found = rows(handler)
                    self.assertEqual(set(found), {"Home", "Work"})
                    self.assertNotIn("data-error", "".join(found.values()))

    def test_only_the_page_can_send_settings(self):
        """Replicata: another website posts settings to the dashboard, by its address or under a name of its own. Or a
        request comes without a body or with a huge one.
        Expectata: all are refused, and nothing changes.
        Resultata if red: any website can take the rows off the page, or fill the memory."""
        text = settings(codex=[WORK])
        with started() as (handler, _, shared):
            for headers, body, status in (("", text, 403), ("X-Refresh: 1\r\nHost: evil.com\r\n", text, 403),
                                          ("X-Refresh: 1\r\n", "", 400), ("X-Refresh: 1\r\n", text + " " * 100000, 400)):
                with self.subTest(headers=headers, size=len(body)):
                    self.assertEqual(request(handler, "POST /settings", body, headers)[0], status)
            self.assertEqual((rows(handler), shared.told), ({}, []))

    def test_new_account_has_a_row_before_its_first_reading(self):
        """Replicata: the page shows an account. Add another one, and open the page before that one is read.
        Expectata: a row for each. The new one has a dash, no age, and a refresh icon that turns, and isn't marked as failed. The
        page asks for a poll at once.
        Resultata if red: for up to five minutes nothing shows that the account was added. Or its row looks as if it had
        been read, or as if that had failed."""
        with started() as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            request(handler, "POST /poll")
            request(handler, "POST /settings", settings(claude=[HOME], codex=[WORK]))
            page = request(handler, "GET /")[1]
            found = quals.OutputQuals.rows(page)
            self.assertEqual(set(found), {"Home", "Work"})
            self.assertIn(">—<", found["Home"])
            self.assertNotIn("is-error", found["Home"])
            self.assertNotIn("data-as-of", found["Home"])
            self.assertEqual({k: "is-loading" in row for k, row in found.items()}, {"Home": True, "Work": False})
            self.assertIn(">5%<", found["Work"])
            self.assertRegex(page, r"<main [^>]*data-fetched-at=\"-")
            request(handler, "POST /poll")
            self.assertIn(">30.0%<", rows(handler)["Home"])

    def test_corrected_entry_is_read_at_once(self):
        """Replicata: add an account with a typo in its folder. Once its row has an error, correct the folder and save.
        Expectata: the next poll reads the account, though the last one was only seconds ago.
        Resultata if red: the row still has the old error for up to five minutes, as if the correction were wrong too."""
        with started(extra=TYPO) as (handler, _, shared):
            seen = []
            for folder in ".codex-wrok", ".codex-work":
                request(handler, "POST /settings", settings(codex=[dict(WORK, home=folder)]))
                request(handler, "POST /poll")
                seen.append("no login there" in rows(handler)["Work"])
        self.assertEqual(seen, [True, False])

    def test_page_dates_from_the_accounts_it_shows(self):
        """Replicata: the page shows two accounts, and one of them was read an hour before the other. Take that one out of
        the settings.
        Expectata: its row goes, and the page dates from the reading of the other one.
        Resultata if red: the page still dates from the older reading. It finds that overdue, polls, and reloads without
        end."""
        with started(extra=LATE) as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME], codex=[WORK]))
            request(handler, "POST /poll")
            shared.hours = 1
            request(handler, f"POST {guts.refresh_path('acct-work')}")
            older = quals.OutputQuals.fetched_ms(request(handler, "GET /")[1])
            request(handler, "POST /settings", settings(codex=[WORK]))
            page = request(handler, "GET /")[1]
        self.assertEqual(list(quals.OutputQuals.rows(page)), ["Work"])
        self.assertGreaterEqual(quals.OutputQuals.fetched_ms(page), older + 3600_000)

    def test_settings_outlive_a_save_of_the_code(self):
        """Replicata: while the page shows an account, save guts.py.
        Expectata: the row stays, with its reading.
        Resultata if red: each save empties the page until the browser has sent its settings again."""
        with started() as (handler, path, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            request(handler, "POST /poll")
            path.write_text(path.read_text(encoding="utf-8") + "\nPOLL_S = 123\n", encoding="utf-8")
            page = request(handler, "GET /")[1]
        self.assertIn("123000", page)
        self.assertIn(">5%<", quals.OutputQuals.rows(page)["Work"])

    def test_change_during_a_poll(self):
        """Replicata: while a poll waits for a slow account, take that account out of the settings. Or take out another one,
        whose turn comes after it.
        Expectata: the row goes at once, and doesn't come back when the poll ends. The poll succeeds, and the next one reads
        the account that is left.
        Resultata if red: a change hangs for as long as the slowest service, the poll fails, or a removed account comes
        back."""
        for left, label in ({"codex": [WORK]}, "Work"), ({"claude": [HOME]}, "Home"):
            with self.subTest(left=label), started(extra="""
plain_claude_card = claude_card
def claude_card(service):
    shared.asked.set()
    assert shared.answer.wait(20)
    return plain_claude_card(service)
""") as (handler, _, shared):
                request(handler, "POST /settings", settings(claude=[HOME], codex=[WORK]))
                with polling(handler, shared):
                    self.assertEqual(request(handler, "POST /settings", settings(**left))[0], 204)
                    self.assertEqual(set(rows(handler)), {label})
                self.assertEqual(set(rows(handler)), {label})
                request(handler, "POST /poll")
                self.assertRegex(rows(handler)[label], r">(30\.0|5)%<")

    def test_correction_during_a_poll(self):
        """Replicata: add an account with a typo in its folder. While the first poll still waits for another service, correct
        the folder and save.
        Expectata: the next poll reads the account.
        Resultata if red: the first poll ends with the old error, which then counts as new. The row has it for five minutes, as
        if the correction were wrong too."""
        with started(extra=TYPO + SLOW_COPILOT) as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[dict(WORK, home=".codex-wrok")], other=["GitHub Copilot"]))
            with polling(handler, shared):
                request(handler, "POST /settings", settings(codex=[WORK], other=["GitHub Copilot"]))
            request(handler, "POST /poll")
            self.assertIn(">5%<", rows(handler)["Work"])
            self.assertNotIn("no login there", rows(handler)["Work"])

    def test_duet_amount_waits_for_no_other_service(self):
        """Replicata: while a poll waits for a slow service, enter Claude Duet's amount. Then take Claude Duet out of the
        settings, and enter another amount in a tab that still has its row.
        Expectata: the first amount is on the page while the poll still waits. The second is refused, and not saved.
        Resultata if red: the entry stays open, and the page as it was, until every service has answered. Or an amount is saved
        that no page shows, and the terminal has a KeyError."""
        with started(extra=SLOW_COPILOT) as (handler, path, shared):
            request(handler, "POST /settings", settings(other=["Claude Duet", "GitHub Copilot"]))
            with polling(handler, shared):
                self.assertEqual(request(handler, "POST /duet", "5/100"), (204, ""))
                self.assertIn(">5.00%<", rows(handler)["Claude Duet"])
            request(handler, "POST /settings", settings(other=["GitHub Copilot"]))
            self.assertEqual(request(handler, "POST /duet", "6/100")[0], 404)
            self.assertEqual(json.loads(path.with_name("duet.json").read_text())["used_usd"], 5)

    def test_amount_for_a_row_that_is_gone_is_refused_in_plain_text(self):
        """Replicata: take Claude Duet out of the settings. Enter an amount in a tab that still has its row.
        Expectata: the reply names what is gone, without any markup, because the entry's tooltip shows it as it is.
        Resultata if red: the tooltip has the source of a web page."""
        with started() as (handler, _, shared):
            request(handler, "POST /settings", settings(claude=[HOME]))
            status, words = request(handler, "POST /duet", "6/100")
        self.assertEqual(status, 404)
        self.assertIn("/duet", words)
        self.assertNotIn("<", words)

    def test_page_that_cant_be_drawn_changes_nothing(self):
        """Replicata: the disk is full. Enter another account in place of the one that is there, and save. Then make room.
        Expectata: the change is refused, with the reason. The old account's row is still there, and its refresh button works.
        Resultata if red: the page says that the change failed, but the server goes by it until the next restart."""
        with started(extra=FULL_DISK) as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            shared.room = False
            status, said = request(handler, "POST /settings", settings(claude=[HOME]))
            shared.room = True
            self.assertEqual(status, 500)
            self.assertIn("disk full", said)
            self.assertEqual(request(handler, f"POST {guts.refresh_path('acct-work')}")[0], 204)
            self.assertEqual(list(rows(handler)), ["Work"])

    def test_poll_that_cant_be_drawn_is_tried_again(self):
        """Replicata: a tab polls while the disk is full. Make room. The tab polls again right away.
        Expectata: the first poll fails. The second one reads the account again, and the page has the reading.
        Resultata if red: the server takes a reading that no page shows for a fresh one. The tab reloads the old page, finds
        it overdue and polls, over and over for five minutes."""
        with started(extra=FULL_DISK) as (handler, _, shared):
            request(handler, "POST /settings", settings(codex=[WORK]))
            shared.room = False
            self.assertEqual(request(handler, "POST /poll")[0], 500)
            shared.room = True
            self.assertEqual(request(handler, "POST /poll")[0], 204)
            self.assertIn(">5%<", rows(handler)["Work"])

    def test_save_of_the_code_during_a_change(self):
        """Replicata: save guts.py. While the server loads it, change the settings.
        Expectata: the page comes from the saved code and goes by the new settings.
        Resultata if red: the old code is back until the next save, and nothing says so."""
        base = guts.http.server.BaseHTTPRequestHandler
        parse = base.parse_request
        with started() as (handler, path, shared):
            def save_during_request(connection):
                parsed = parse(connection)
                if connection.command == "POST":
                    path.write_text(path.read_text(encoding="utf-8") + """
POLL_S = 123
shared.asked.set()
assert shared.answer.wait(20)
""", encoding="utf-8")
                    # Another tab asks, so the server loads the code. That takes until the change has arrived too.
                    threading.Thread(target=request, args=(handler, "GET /revision")).start()
                    self.assertTrue(shared.asked.wait(20))
                    threading.Timer(0.5, shared.answer.set).start()
                return parsed

            with mock.patch.object(base, "parse_request", save_during_request):
                self.assertEqual(request(handler, "POST /settings", settings(codex=[WORK])), (204, ""))
            page = request(handler, "GET /")[1]
        self.assertIn("123000", page)
        self.assertEqual(list(quals.OutputQuals.rows(page)), ["Work"])


if __name__ == "__main__":
    unittest.main()
