"""Offline round trips between a publisher and the public WSGI app."""
import datetime as dt
import io
import json
import tempfile
import unittest
from unittest import mock

from quals import NOW, CODEX_FIXTURE
import quals
import quotidian
import quotidiguts as q
import sharing


class SharingQuals(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.keys = {"": "a" * 48, "alice": "b" * 48}
        self.server = sharing.receiver(self.keys, directory.name)
        self.card = q.Card("OpenAI Codex", q.parse_codex(CODEX_FIXTURE)[0], NOW)

    def request(self, path, body=None, key=""):
        result = []
        env = {"REQUEST_METHOD": "GET" if body is None else "PUT", "PATH_INFO": path,
               "HTTP_AUTHORIZATION": "Bearer " + key, "CONTENT_TYPE": "application/json",
               "CONTENT_LENGTH": str(len(body or b"")), "wsgi.input": io.BytesIO(body or b"")}
        response = b"".join(self.server(env, lambda status, headers: result.append(int(status[:3]))))
        return result[0], response.decode()

    def test_round_trip(self):
        """Replicata: upload a mixed set of local readings and errors, then fetch anonymously.
        Expectata: only chart data, names and clocks reach the receiver. No controls can write locally.
        Resultata if red: a viewer learns diagnostics, account identifiers, balances or token totals."""
        self.card.tokens = q.TokenUsage(987656789)
        self.card.benefits = q.Benefits(extra="private balance")
        cards = [self.card, q.Card("Claude Duet", [q.Window("credit", 20, None, edit_value="71/355")], NOW),
                 q.Card("private name", [], NOW, error="/Users/private/.login")]
        body = sharing.packet(cards)
        for secret in ("acct-personal", "OpenAI Codex", "private", "987656789", "71/355"):
            self.assertNotIn(secret.encode(), body)
        self.assertEqual(self.request("/", body, self.keys[""])[0], 204)
        status, page = self.request("/")
        self.assertEqual(status, 200)
        markup = page.split("<script>")[0].split("<body>")[1]
        self.assertIn(">44%<", markup)
        self.assertIn(">20%<", markup)
        self.assertEqual(markup.count("data-resets-at="), 2)
        self.assertNotIn("data-refresh=", markup)
        self.assertNotIn("data-duet=", markup)
        self.assertNotIn("127.0.0.1", page)
        self.assertNotIn(self.keys[""], page)

    def test_isolation(self):
        """Replicata: put updates at / and /alice, attempt a cross-write, roll Alice's graph forward.
        Expectata: each path has its own readings and write authority.
        Resultata if red: a visitor overwrites a page or sees another user's data on a graph."""
        a = self.keys["alice"]
        body = sharing.packet([self.card])
        for key in ("", a):
            self.assertEqual(self.request("/", body, key)[0], 403)
        self.assertEqual(self.request("/../alice", body, a)[0], 404)
        self.assertEqual(self.request("/alice", body, a)[0], 204)
        self.assertEqual(self.request("/", sharing.packet([quals.OutputQuals.codex_week("OpenAI Codex", 91)]),
                                      self.keys[""])[0], 204)
        self.card.as_of += dt.timedelta(minutes=5)
        self.card.windows[1].used_pct = 56
        self.assertEqual(self.request("/alice", sharing.packet([self.card]), a)[0], 204)
        _, page = self.request("/alice")
        self.assertIn(">56%<", page)
        self.assertIn("44%", page)
        self.assertNotIn("91%", page)
        self.assertIn(">91%<", self.request("/")[1])

    def test_bad_upload(self):
        """Replicata: send HTML as a label and follow with malformed or excessive uploads.
        Expectata: escaped data only, last good page preserved. Resultata if red: executable or blank pages."""
        self.card.account_name = '</script><script>alert(1)</script>'
        body = sharing.packet([self.card])
        key = self.keys[""]
        self.assertEqual(self.request("/", body, key)[0], 204)
        before = self.request("/")
        self.assertNotIn(self.card.account_name, before[1])
        self.assertIn("&lt;script&gt;", before[1])
        for invalid in (b"null", b"[]", body.replace(b"44.0", b"NaN"), b"{}" * 50000):
            self.assertIn(self.request("/", invalid, key)[0], (400, 413))
        self.assertEqual(before, self.request("/"))

    def test_publish(self):
        """Replicata: run one scheduled upload with a fresh local account.
        Expectata: reuse the cached provider response and PUT only the public packet over HTTPS.
        Resultata if red: each viewer incurs another read or the key enters the URL."""
        at = q.now()
        read = mock.Mock(return_value=self.card)
        with quals.Home().env(), mock.patch.object(q, "readers", return_value={self.card.service: read}), \
                mock.patch.object(q, "now", return_value=at), mock.patch("sharing.urllib.request.urlopen") as send:
            handler = quotidian.make_handler([self.card], at)
            send.return_value.__enter__.return_value.status = 204
            sharing.publish(handler, "alice", self.keys["alice"])
            read.assert_not_called()
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, "https://quotidian.dreev.es/alice")
        self.assertEqual(request.get_method(), "PUT")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + self.keys["alice"])
        self.assertEqual(json.loads(request.data), json.loads(sharing.packet([self.card])))
