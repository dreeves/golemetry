"""Offline round trips between a publisher and the public WSGI app."""
import contextlib
import datetime as dt
import html
import io
import json
import re
import runpy
import tempfile
import threading
import unittest
import urllib.error
import wsgiref.simple_server
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from quals import NOW, CODEX_FIXTURE
import quals
import golemetry
import golemguts as guts
import settings_quals
import sharing


class SharingQuals(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.keys = {"": "a" * 48, "alice": "b" * 48}
        self.server = sharing.receiver(self.keys, directory.name)
        self.card = guts.Card("OpenAI Codex", guts.parse_codex(CODEX_FIXTURE)[0], NOW)

    def named_by_provider(self, name):
        """The account has no short name, so its row has the provider's name for it."""
        login = guts.CodexLogin(home=".codex-personal", account="acct-personal")
        patch = mock.patch.dict(guts.CODEX_LOGINS, {self.card.service: login})
        patch.start()
        self.addCleanup(patch.stop)
        self.card.account_name = name

    def ask(self, method, path, body=b"", key="", **env):
        """The status, content type and body of the receiver's reply. `env` replaces parts of the request."""
        got = {}
        env = {"REQUEST_METHOD": method, "PATH_INFO": path,
               "HTTP_AUTHORIZATION": "Bearer " + key, "CONTENT_TYPE": "application/json",
               "CONTENT_LENGTH": str(len(body)), "wsgi.input": io.BytesIO(body), **env}
        response = b"".join(self.server(env, lambda status, headers: got.update(headers, status=int(status[:3]))))
        return got["status"], got["Content-Type"], response

    def request(self, path, body=None, key=""):
        status, _, response = self.ask("GET", path) if body is None else self.ask("PUT", path, body, key)
        return status, response.decode()

    def test_round_trip(self):
        """Replicata: upload a mixed set of local readings and errors, then fetch anonymously.
        Expectata: only chart data, names and clocks reach the receiver. No controls can write locally.
        Resultata if red: a viewer learns diagnostics, account identifiers, balances or token totals."""
        self.card.tokens = guts.TokenUsage(987656789)
        self.card.benefits = guts.Benefits(extra="private balance")
        cards = [self.card, guts.Card("Claude Duet", [guts.Window("credit", 20, None, edit_value="71/355")], NOW),
                 guts.Card("private name", [], NOW, error="/Users/private/.login")]
        body = guts.packet(cards)
        for secret in ("acct-personal", "OpenAI Codex", "private", "987656789", "71/355"):
            self.assertNotIn(secret.encode(), body)
        self.assertEqual(self.request("/", body, self.keys[""])[0], 204)
        status, page = self.request("/")
        self.assertEqual(status, 200)
        markup = page.split("<script>")[0].split("<body>")[1]
        self.assertIn(">44%<", markup)
        self.assertIn(">20.00%<", markup)
        self.assertEqual(markup.count("data-resets-at="), 2)
        self.assertNotIn("data-refresh=", markup)
        self.assertNotIn("data-duet=", markup)
        self.assertNotIn("127.0.0.1", page)
        self.assertNotIn(self.keys[""], page)

    def test_idle_quota_leads_as_on_the_laptop(self):
        """Replicata: Antigravity Opus/GPT is at 100% an hour before its reset. Two hours after the reset it
        is at 0% with no new reset time, because nobody has used it since. Codex is on pace. Upload both times.
        Expectata: the public page lists Opus/GPT first, with a clock counting up from the reset it passed.
        Resultata if red: the one quota going to waste is last on the public page and has no clock."""
        def upload(at, used, reset):
            other = guts.Card("Antigravity", [guts.Window("Claude and GPT models weekly", used, reset, 7 * 86400)], at)
            with mock.patch.object(guts, "now", return_value=at):
                self.assertEqual(self.request("/", guts.packet([self.card, other]), self.keys[""])[0], 204)
        hour = dt.timedelta(hours=1)
        reset = NOW + hour
        upload(NOW, 100, reset)
        upload(reset + 2 * hour, 0, None)
        rows = quals.OutputQuals.rows(self.request("/")[1])
        self.assertEqual(list(rows), ["Antigravity Opus/GPT", "Codex"])
        self.assertIn(f'data-resets-at="{int(reset.timestamp() * 1000)}"', rows["Antigravity Opus/GPT"])

    def test_rows_are_in_the_laptops_order(self):
        """Replicata: Codex's week ends in 100 hours and METU Codex's in 50, but Codex has a free reset that runs out in 24.
        Copilot reports nothing but a five-hour limit, which ends in one. Upload.
        Expectata: the page lists them as the laptop does, Codex first and Copilot last.
        Resultata if red: visitors see another quota on top than the one that is up next."""
        def card(service, name, used, hours, period, **more):
            return guts.Card(service, [guts.Window(name, used, NOW + dt.timedelta(hours=hours), period * 3600, burst=period == 5)], NOW, **more)
        soon = guts.Benefits(1, (NOW + dt.timedelta(hours=24),))
        cards = [card("GitHub Copilot", "5h", 10, 1, 5), card("Codex METU", "168h", 50, 50, 168),
                 card("OpenAI Codex", "168h", 44, 100, 168, benefits=soon)]
        with mock.patch.object(guts, "now", return_value=NOW):
            self.assertEqual(self.request("/", guts.packet(cards), self.keys[""])[0], 204)
        laptop, public = (list(quals.OutputQuals.rows(page)) for page in (guts.html_page(cards, NOW), self.request("/")[1]))
        self.assertEqual(public, laptop)
        self.assertEqual(laptop, ["Codex", "METU Codex", "5h"])

    def test_bars_read_as_on_the_laptop(self):
        """Replicata: Claude reports tenths. Its week is at 80%, with Fable at 50% of its half and the five-hour limit at 31%.
        Copilot is at 5%. Upload.
        Expectata: the page shows the laptop's percentages to the same decimal place, in the rows, their graphs and their
        tooltips, and the same bar has the orange bracket.
        Resultata if red: 5.0% becomes 5%, or a bar that has gone past its half looks merely full."""
        def window(name, used, period, burst=False):
            return guts.Window(name, used, NOW + dt.timedelta(hours=1), period * 3600, burst=burst)
        cards = [guts.Card("Claude plan", [window("five_hour", 31, 5, True), window("seven_day", 80, 168), window("Fable weekly", 50, 168)], NOW),
                 guts.Card("GitHub Copilot", [window("premium_interactions", 5, 720)], NOW)]

        def read(page):
            """Every percentage but those in a name's tooltip, which stays on the laptop."""
            rows = quals.OutputQuals.rows(re.sub(r'<span class="name" title="[^"]*"', "<span", page))
            return {label: ("fable-limit" in row, re.findall(r'(?<=>|"|·)[^<>"·]*\d%', html.unescape(row)))
                    for label, row in rows.items()}
        with mock.patch.object(guts, "now", return_value=NOW):
            self.assertEqual(self.request("/", guts.packet(cards), self.keys[""])[0], 204)
        self.assertEqual(read(self.request("/")[1]), read(guts.html_page(cards, NOW)))

    def test_email_address_stays_private(self):
        """Replicata: publish a personal Claude account that has no short name. Claude names its organization
        after its owner's email address.
        Expectata: the upload is refused on the laptop. Resultata if red: the address is on a public page."""
        self.named_by_provider("someone@example.com's Organization")
        with self.assertRaises(AssertionError):
            guts.packet([self.card])

    def test_new_color_needs_no_second_list(self):
        """Replicata: give Copilot's bar a new color in golemguts.py and upload. Then upload a "color" that
        closes the style attribute's var() and goes on.
        Expectata: the first is drawn, the second refused.
        Resultata if red: a new color stops all uploads, or an upload can inject its own style."""
        card = guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 5, None)], NOW)
        for color, code in (("--c-mauve", 204), ("--c-mauve);x:url(y", 400)):
            with self.subTest(color=color), mock.patch.dict(guts.BAR_META, {(card.service, card.windows[0].name): ("Copilot", color)}):
                self.assertEqual(self.request("/", guts.packet([card]), self.keys[""])[0], code)
        self.assertIn("var(--c-mauve)", self.request("/")[1])

    def test_refused_upload_says_which_row(self):
        """Replicata: upload two accounts whose workspaces share a name.
        Expectata: the receiver refuses, and the publisher's terminal shows the name they share.
        Resultata if red: the page stops updating and neither end says why."""
        self.named_by_provider("North Codex")
        code, said = self.request("/", guts.packet([self.card, self.card]), self.keys[""])
        self.assertEqual(code, 400)
        self.assertIn("North Codex", said)
        refused = urllib.error.HTTPError("https://example.com", code, "Bad Request", None, io.BytesIO(said.encode()))
        with refused, mock.patch("sharing.urllib.request.urlopen", side_effect=refused):
            with self.assertRaisesRegex(Exception, "North Codex"):
                sharing.publish(SimpleNamespace(packet=lambda: guts.packet([self.card])), "", self.keys[""])

    def test_start_to_public_page(self):
        """Replicata: put users.json beside the receiver and publish.json beside the dashboard. Start both. The browser takes a
        moment to open the page, which hands over the settings.
        Expectata: the public page shows the row of the account in the settings, and nothing about tokens, waste and the
        settings, which stay on the laptop.
        Resultata if red: a break between the two ends goes unnoticed until the day it is deployed. Or the first upload has no
        rows, and is refused."""
        uploaded = threading.Event()
        self.addCleanup(guts.configure_accounts, **quals.ACCOUNTS, prefer_fable=True)

        def pause(seconds):
            """The publisher's thread ends after its first upload, where it would otherwise wait for the next."""
            uploaded.set()
            raise SystemExit

        class Quiet(wsgiref.simple_server.WSGIRequestHandler):
            def log_message(self, *args):
                pass
        server = wsgiref.simple_server.make_server("127.0.0.1", 0, sharing.application, handler_class=Quiet)
        self.addCleanup(server.server_close)
        with quals.Home().env(), contextlib.chdir(guts.data_dir()):
            Path("users.json").write_text(json.dumps({"alice": self.keys["alice"]}))
            Path("publish.json").write_text(json.dumps({"slug": "alice", "key": self.keys["alice"]}))
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
            local = mock.Mock(serve_forever=lambda: self.assertTrue(uploaded.wait(20)))
            guts.configure_accounts(claude={}, codex={}, other=[], prefer_fable=False)  # What a start has.

            def browser(url):
                self.assertFalse(uploaded.wait(0.3))
                self.assertEqual(settings_quals.request(local.RequestHandlerClass, "POST /settings",
                                                        settings_quals.settings(codex=[settings_quals.WORK])), (204, ""))
            with settings_quals.started() as (_, path, _), mock.patch.object(guts, "SOURCE", str(path)), \
                    mock.patch.object(golemetry, "make_server", return_value=local), \
                    mock.patch("webbrowser.open", side_effect=browser), \
                    mock.patch.object(sharing, "ORIGIN", f"http://127.0.0.1:{server.server_port}"), \
                    mock.patch.object(sharing, "time", mock.Mock(sleep=pause)), \
                    mock.patch.object(golemetry, "time", mock.Mock(sleep=mock.Mock(side_effect=SystemExit))), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(golemetry.main([]), 0)
            server.shutdown()
            page = Path("shared", "user-alice", "index.html").read_text()
        self.assertEqual(list(quals.OutputQuals.rows(page)), ["Work"])
        self.assertNotIn("<footer", page)
        self.assertNotIn(settings_quals.WORK["account"], page)

    def test_icon_and_link_preview_are_served(self):
        """Replicata: open the public page and paste its address in a chat.
        Expectata: the tab icon and the preview picture load. Resultata if red: both are missing."""
        for name, mime in (("favicon.svg", "image/svg+xml"), ("preview.png", "image/png")):
            with self.subTest(name):
                self.assertEqual(self.ask("GET", "/" + name), (200, mime, Path(sharing.__file__).with_name(name).read_bytes()))

    def test_only_a_whole_json_put_publishes(self):
        """Replicata: send a good upload with another method, as another type of content, or cut short.
        Expectata: each is refused and nothing is published. Resultata if red: half an upload replaces the page."""
        body = guts.packet([self.card])
        for code, method, env in ((405, "POST", {}), (415, "PUT", {"CONTENT_TYPE": "text/plain"}),
                                  (400, "PUT", {"CONTENT_LENGTH": str(len(body) + 1)})):
            with self.subTest(code=code):
                self.assertEqual(self.ask(method, "/", body, self.keys[""], **env)[0], code)
                self.assertEqual(self.request("/")[0], 404)
        self.assertEqual(self.request("/", body, self.keys[""])[0], 204)

    def test_isolation(self):
        """Replicata: put updates at / and /alice, attempt a cross-write, roll Alice's graph forward.
        Expectata: each path has its own readings and write authority.
        Resultata if red: a visitor overwrites a page or sees another user's data on a graph."""
        a = self.keys["alice"]
        body = guts.packet([self.card])
        for key in ("", a):
            self.assertEqual(self.request("/", body, key)[0], 403)
        self.assertEqual(self.request("/../alice", body, a)[0], 404)
        self.assertEqual(self.request("/alice", body, a)[0], 204)
        self.assertEqual(self.request("/", guts.packet([quals.OutputQuals.codex_week("OpenAI Codex", 91)]),
                                      self.keys[""])[0], 204)
        self.card.as_of += dt.timedelta(minutes=5)
        self.card.windows[1].used_pct = 56
        self.assertEqual(self.request("/alice", guts.packet([self.card]), a)[0], 204)
        _, page = self.request("/alice")
        self.assertIn(">56%<", page)
        self.assertIn("44%", page)
        self.assertNotIn("91%", page)
        self.assertIn(">91%<", self.request("/")[1])

    def test_bad_upload(self):
        """Replicata: send HTML as a label and follow with malformed or excessive uploads.
        Expectata: escaped data only, last good page preserved. Resultata if red: executable or blank pages."""
        self.named_by_provider('</script><script>alert(1)</script>')
        body = guts.packet([self.card])
        key = self.keys[""]
        self.assertEqual(self.request("/", body, key)[0], 204)
        before = self.request("/")
        self.assertNotIn(self.card.account_name, before[1])
        self.assertIn("&lt;script&gt;", before[1])
        for invalid in (b"null", b"[]", body.replace(b"44.0", b"NaN"), body.replace(b'"expiries":[', b'"expiries":["soon"'),
                        body.replace(b'"places":0', b'"places":3'), body.replace(b'"fable_limit":false', b'"fable_limit":"no"'),
                        b"{}" * 50000):
            self.assertIn(self.request("/", invalid, key)[0], (400, 413))
        self.assertEqual(before, self.request("/"))

    def test_malformed_path_or_key(self):
        """Replicata: publish.json or users.json has a path with a capital or a slash, or a key that was cut short. Or two
        paths in users.json have one key.
        Expectata: neither end starts.
        Resultata if red: uploads go nowhere, or whoever has one page's key can write the other."""
        key = self.keys["alice"]
        for slug, secret in (("Alice", key), ("alice/", key), ("alice", key[:20]), ("alice", key + "\n")):
            with self.subTest(slug=slug, length=len(secret)):
                with mock.patch.object(sharing, "threading"), self.assertRaises(ValueError):
                    sharing.start(None, slug, secret)
                with self.assertRaises(ValueError):
                    sharing.receiver({slug: secret}, "shared")
        with self.assertRaises(ValueError):
            sharing.receiver({"": key, "alice": key}, "shared")

    def test_uploads_go_on_after_a_failed_one(self):
        """Replicata: the receiver can't be reached. At the next upload another website answers at its address, and at the
        one after that all is well.
        Expectata: the terminal has the reason of each failure, and the third upload goes out.
        Resultata if red: one bad moment ends the uploads until a restart, or a wrong address looks like success."""
        def answer(status):
            response = mock.MagicMock()
            response.__enter__.return_value.status = status
            return response

        def pause(seconds):
            """The publisher's thread ends after its third upload, where it would otherwise wait for the next."""
            if send.call_count == 3:
                done.set()
                raise SystemExit
        done = threading.Event()
        with mock.patch.object(sharing, "time", mock.Mock(sleep=pause)), contextlib.redirect_stderr(io.StringIO()) as terminal, \
                mock.patch("sharing.urllib.request.urlopen",
                           side_effect=[urllib.error.URLError("no route"), answer(200), answer(204)]) as send:
            sharing.start(SimpleNamespace(packet=lambda: b"{}", settled=mock.Mock()), "", self.keys[""])
            self.assertTrue(done.wait(20))
        said = terminal.getvalue()
        self.assertEqual(said.count("Traceback"), 2)
        self.assertIn("no route", said)
        self.assertIn("ValueError: 200", said)

    def test_publish(self):
        """Replicata: run one scheduled upload with a fresh local account.
        Expectata: reuse the cached provider response and PUT only the public packet over HTTPS.
        Resultata if red: each viewer incurs another read or the key enters the URL."""
        at = guts.now()
        read = mock.Mock(return_value=self.card)
        with quals.Home().env(), mock.patch.object(guts, "readers", return_value={self.card.service: read}), \
                mock.patch.object(guts, "now", return_value=at), mock.patch("sharing.urllib.request.urlopen") as send:
            handler = golemetry.make_handler([self.card], at)
            send.return_value.__enter__.return_value.status = 204
            sharing.publish(handler, "alice", self.keys["alice"])
            read.assert_not_called()
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://golemetry.dreev.es/alice")
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.keys["alice"])
        self.assertEqual(json.loads(request.data), json.loads(guts.packet([self.card])))

    def test_upload_follows_a_changed_setting(self):
        """Replicata: uploads are on. Give an account another short name in the settings and close the page. Then let the next
        upload run.
        Expectata: the upload has the new name.
        Resultata if red: a name that gives too much away stays public until the account is next read."""
        sent = []
        with settings_quals.started() as (handler, _, _), mock.patch("sharing.urllib.request.urlopen") as send:
            send.return_value.__enter__.return_value.status = 204
            for short in ("Employer Codex", "Work Codex"):
                settings_quals.request(handler, "POST /settings", settings_quals.settings(codex=[dict(settings_quals.WORK, short=short)]))
                sharing.publish(handler, "", self.keys[""])
                sent.append([row["label"] for row in json.loads(send.call_args.args[0].data)])
        self.assertEqual(sent, [["Employer Codex"], ["Work Codex"]])

    def test_path_listed_twice(self):
        """Replicata: copy an entry in users.json for another person and leave its path as it was.
        Expectata: the receiver fails and names the file and the path.
        Resultata if red: Python's JSON reader keeps the last of the two, and the first person's uploads are refused."""
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            Path("users.json").write_text('{"alice": "%s", "alice": "%s"}' % tuple(self.keys.values()))
            with self.assertRaisesRegex(AssertionError, "users.json.*alice"):
                sharing.application({}, None)
