"""Quals for the logins of Claude Code and Codex: switching between accounts, and signing in again.

A parked login is one that neither tool is using: the dashboard keeps it in a folder of its own (the
account's dashboard folder plus "-parked") until its account is switched back to."""
import contextlib
import dataclasses
import datetime as dt
import hashlib
import html
import http.server
import io
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import quals
from quals import CODEX_FIXTURE, EXPIRED, FRESH, NOW, Home, codex_reply, fake_fetch
import golemetry
import guts


def claude_content(service, token, expires_ms=FRESH, ends_ms=FRESH, **extra):
    """What Claude Code stores for a login of `service`'s organization, beside anything in `extra`. `ends_ms` is when the
    login itself runs out, about four weeks after its sign-in."""
    return {"claudeAiOauth": {"accessToken": token, "refreshToken": "R-" + token, "expiresAt": expires_ms,
                              "refreshTokenExpiresAt": ends_ms, "organizationUuid": guts.CLAUDE_LOGINS[service].org}, **extra}


def codex_content(service, token):
    """What Codex stores for a login of `service`'s account."""
    return {"tokens": {"account_id": guts.CODEX_LOGINS[service].account, "refresh_token": token}, "last_refresh": "x"}


def claude_login(h, folder, *args, **kwargs):
    """Store the login that `claude_content` describes in `folder`."""
    return store(h, folder, claude_content(*args, **kwargs))


def codex_login(h, folder, *args):
    return store(h, folder, codex_content(*args), "auth.json")


def store(h, folder, content, name=".credentials.json"):
    os.makedirs(os.path.join(h.dir, folder), exist_ok=True)
    Path(h.dir, folder, name).write_text(json.dumps(content))
    return content


def stored(h, folder, name=".credentials.json"):
    path = Path(h.dir, folder, name)
    return json.loads(path.read_text()) if path.exists() else None


def sign_in_program(h, name, made, before="pass"):
    """Put a stand-in for `name`, claude or codex, on PATH. Its browser sign-in logs its process, its arguments, the folder
    it was pointed at and the login its tool has meanwhile, runs the Python in `before`, and stores `made` in that folder.
    For anything else it is the stand-in that was there before. Returns a function that reads the log."""
    variable, file = {"claude": ("CLAUDE_CONFIG_DIR", ".credentials.json"), "codex": ("CODEX_HOME", "auth.json")}[name]
    path, log = os.path.join(h.bin, name), Path(h.dir, name + ".sign-ins")
    if os.path.exists(path):
        os.replace(path, path + "-real")
    log.touch()
    h._write_bin(name, f"""#!{sys.executable}
import json, os, sys, time
if "login" not in sys.argv:
    os.execv({path + "-real"!r}, [{path + "-real"!r}, *sys.argv[1:]])
folder = os.environ[{variable!r}]
with open({os.path.join(h.dir, "." + name, file)!r}) as f:
    in_use = json.load(f)
with open({str(log)!r}, "a") as f:
    f.write(json.dumps([os.getpid(), sys.argv[1:], os.path.basename(folder), in_use]) + "\\n")
{before}
with open(os.path.join(folder, {file!r}), "w") as f:
    json.dump({made!r}, f)
""")
    return lambda: [json.loads(line) for line in log.read_text().splitlines()]


def codex_refusing(h, refusal, service="OpenAI Codex", folder=".codex-personal-parked"):
    """Put a stand-in for `codex` on PATH that answers `refusal` in `folder` until that holds a login with the token NEW,
    and with the usage of `service`'s account from then on."""
    reply = codex_reply(service, CODEX_FIXTURE)
    h.fake_codex({folder: reply})
    program = Path(h.bin, "codex")
    program.write_text(program.read_text().replace(repr(reply), f"""(
        {reply!r} if os.path.exists(os.path.join(folder, "auth.json")) and "NEW" in open(os.path.join(folder, "auth.json")).read()
        else {{"error": {refusal!r}}})"""))


# What codex 0.177.3 answers for a folder without a login, and for one whose login ChatGPT refuses because it has run out.
SIGNED_OUT = {"code": -32600, "message": "codex account authentication required to read rate limits"}
RAN_OUT = {"code": -32603, "message": "failed to fetch codex rate limits: GET https://chatgpt.com/backend-api/wham/usage "
                                      "failed: 401 Unauthorized; content-type=application/json; body={}"}


def post(handler, path):
    """Returns the reply's status and words."""
    with contextlib.redirect_stderr(io.StringIO()):
        status, _, words = quals.OutputQuals().send(handler, f"POST {path} HTTP/1.0\r\nX-Refresh: 1\r\n\r\n".encode())
    return status, words


def click(handler, service):
    """Click the switch on `service`'s row."""
    return post(handler, guts.switch_path(service))


def switch(service):
    """Click the switch on `service`'s row, and fail with the server's words if it refuses."""
    status, words = click(golemetry.make_handler(), service)
    assert status == 204, words


def cards():
    """One reading of each Claude and Codex account."""
    return [quals.OutputQuals.claude_card(s, 30, 10) for s in guts.CLAUDE_LOGINS] + [
        quals.OutputQuals.codex_week(s, 5) for s in guts.CODEX_LOGINS]


def highlighted(handler):
    """The labels of the rows that the page the server now serves marks as the accounts in use."""
    return marked(quals.OutputQuals().send(handler, b"GET / HTTP/1.0\r\n\r\n")[2])


def marked(page):
    return {label for label, row in quals.OutputQuals.rows(page).items() if re.match(r'[^"]*is-active', row)}


def wait_for(condition, seconds=10):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


class Keychain:
    """Stands in for macOS's `security`, for Claude Code asked for usage, which refreshes the login of the config folder
    it is pointed at, and for its browser sign-in. Claude Code must be started in a folder that exists. `refused` holds
    the names of items that can't be read, `idle` the kinds of command, "write" and "delete", that report success and do
    nothing."""

    def __init__(self, home):
        self.home, self.items, self.runs, self.refused, self.idle = home, {}, [], set(), set()

    def item(self, folder):
        """The name of the item that belongs to a config folder in the home folder."""
        return "Claude Code-credentials-" + hashlib.sha256(os.path.join(self.home, folder).encode()).hexdigest()[:8]

    def tokens(self):
        return {name: json.loads(text)["claudeAiOauth"]["accessToken"] for name, text in self.items.items()}

    def run(self, cmd, **kw):
        done = lambda code, out="": SimpleNamespace(returncode=code, stdout=out, stderr="")
        if cmd[:2] == ["security", "find-generic-password"]:
            name = cmd[cmd.index("-s") + 1]
            if name in self.refused:
                return done(36)
            return done(0, self.items[name]) if name in self.items else done(44)
        if cmd == ["security", "-i"]:
            _, name, data = re.fullmatch(r'add-generic-password -U -a "([^"]+)" -s "([^"]+)" -X "([0-9a-f]*)"\n',
                                         kw["input"]).groups()
            # As on the real Keychain on Dec 21: a longer command is cut, fails, and leaves the cut hex in the item.
            if len(kw["input"]) > 4096:
                self.items[name] = data[:4000]
                return done(1)
            if "write" not in self.idle:
                self.items[name] = bytes.fromhex(data).decode()
            return done(0)
        if cmd[:2] == ["security", "delete-generic-password"]:
            if "delete" not in self.idle:
                del self.items[cmd[cmd.index("-s") + 1]]
            return done(0)
        folder = os.path.relpath(kw["env"]["CLAUDE_CONFIG_DIR"], self.home)
        assert os.path.isdir(kw["cwd"]), f"no such folder to run Claude Code in: {kw['cwd']}"
        if "login" in cmd:
            self.items[self.item(folder)] = json.dumps(claude_content("Claude plan", "SIGNED-IN"))
        else:
            assert cmd[1:] == ["-p", "/usage"], cmd
            login = json.loads(self.items[self.item(folder)])
            login["claudeAiOauth"].update(accessToken="REFRESHED", expiresAt=FRESH)
            self.items[self.item(folder)] = json.dumps(login)
        self.runs.append(("sign-in" if "login" in cmd else "refresh", folder))
        return done(0, "ok")

    @contextlib.contextmanager
    def env(self, h):
        with h.env(), mock.patch("platform.system", return_value="Darwin"), mock.patch.object(guts.subprocess, "run", self.run):
            yield


class SwitchQuals(unittest.TestCase):
    def test_macos_switch_refreshes_a_parked_login_whose_folder_was_never_made(self):
        """Replicata: on macOS, Claude Code is signed in to Team, in the Keychain item of its default
        folder. The personal login is parked in the Keychain item of its parking folder, with an access
        token that expired hours ago, as a parked login's has after 8 hours. The parking folder itself
        was never made on disk. Switch to the personal account.
        Expectata: Claude Code refreshes the parked login in its parking folder, the default item then
        holds that refreshed personal login, Team's login is in the item of Team's parking folder, and
        the personal parking item is gone.
        Resultata if red: on a Mac, switching to a login parked for more than 8 hours fails, because
        there is no folder to run Claude Code in."""
        h = Home()
        h._write_bin("claude", "#!/bin/sh\n")
        chain = Keychain(h.dir)
        chain.items["Claude Code-credentials"] = json.dumps(claude_content("Claude Team", "ACTIVE-TEAM"))
        chain.items[chain.item(".claude-personal-parked")] = json.dumps(
            claude_content("Claude plan", "PARKED-PERSONAL", EXPIRED))
        with chain.env(h):
            switch("Claude plan")
        self.assertEqual(chain.runs, [("refresh", ".claude-personal-parked")])
        self.assertEqual(chain.tokens(), {"Claude Code-credentials": "REFRESHED",
                                          chain.item(".claude-team-parked"): "ACTIVE-TEAM"})

    def test_macos_first_switch_signs_in_beside_the_login_in_use(self):
        """Replicata: on macOS, Claude Code is signed in to Team and nothing is parked. Switch to the personal account and
        sign in in the browser.
        Expectata: one sign-in, in the personal account's parking folder, which didn't exist. Claude Code's own item then
        holds the new personal login, Team's login is parked, and no third item is left.
        Resultata if red: on a Mac the first switch fails, or the sign-in overwrites Team's login."""
        h = Home()
        chain = Keychain(h.dir)
        chain.items["Claude Code-credentials"] = json.dumps(claude_content("Claude Team", "ACTIVE-TEAM"))
        with chain.env(h):
            switch("Claude plan")
        self.assertEqual(chain.runs, [("sign-in", ".claude-personal-parked")])
        self.assertEqual(chain.tokens(), {"Claude Code-credentials": "SIGNED-IN",
                                          chain.item(".claude-team-parked"): "ACTIVE-TEAM"})

    def test_macos_slot_too_long_to_write_is_left_alone(self):
        """Replicata: on macOS, Claude Code is signed in to Team, and its Keychain item also holds 3 KB of an
        MCP server's tokens. The personal login is parked. Switch to the personal account. (`security -i`
        cuts a command at 4,096 characters. On Dec 21 a longer one failed and left cut-off hex in a scratch
        item.)
        Expectata: the switch fails loudly. Claude Code's item still holds Team's login and the MCP tokens,
        the personal login is still parked, and there is no third item.
        Resultata if red: Claude Code's item is overwritten with garbage. It is signed out, the MCP tokens
        are gone, and every later switch fails on the unreadable item. Or a second copy of Team's login is left behind,
        which stops working at the first refresh and later gets in the way of a new sign-in."""
        h = Home()
        chain = Keychain(h.dir)
        before = {"Claude Code-credentials": json.dumps(claude_content("Claude Team", "A", mcpOAuth={"server": "x" * 3000})),
                  chain.item(".claude-personal-parked"): json.dumps(claude_content("Claude plan", "P"))}
        chain.items.update(before)
        with chain.env(h), self.assertRaises(AssertionError):
            switch("Claude plan")
        self.assertEqual(chain.items, before)

    def test_macos_unreadable_item_hides_only_the_highlight(self):
        """Replicata: on macOS, the Keychain refuses to read Claude Code's own item, as when it is locked and nobody answers
        its prompt. Start the dashboard. The numbers come from other logins, which can be read.
        Expectata: the page has every row and its numbers, without a highlight on Claude's. The terminal says why.
        Resultata if red: the dashboard doesn't start, and no row of any service can be refreshed."""
        h = Home()
        chain = Keychain(h.dir)
        chain.refused.add("Claude Code-credentials")
        with chain.env(h), mock.patch.object(guts, "now", return_value=NOW), contextlib.redirect_stderr(io.StringIO()) as said:
            page = guts.draw_dashboard(cards())
        self.assertEqual(quals.OutputQuals.rows(page).keys(), quals.OutputQuals.rows(guts.html_page(cards(), NOW)).keys())
        self.assertFalse({label for label in marked(page) if "Fable" in label})
        self.assertIn("security find-generic-password: 36", said.getvalue())

    def test_macos_refusal_to_read_is_not_a_signed_out_tool(self):
        """Replicata: on macOS, Claude Code is signed in to Team and the personal login is parked. The Keychain refuses
        to read Claude Code's item: `security` exits with 36, as when the Keychain is locked and nobody answers its
        prompt. Switch to the personal account.
        Expectata: the switch fails loudly and no item changes.
        Resultata if red: Claude Code passes for signed out, and Team's login is overwritten and lost."""
        h = Home()
        chain = Keychain(h.dir)
        before = {"Claude Code-credentials": json.dumps(claude_content("Claude Team", "ACTIVE-TEAM")),
                  chain.item(".claude-personal-parked"): json.dumps(claude_content("Claude plan", "PARKED-PERSONAL"))}
        chain.items.update(before)
        chain.refused.add("Claude Code-credentials")
        with chain.env(h), self.assertRaises(AssertionError):
            switch("Claude plan")
        self.assertEqual(chain.items, before)

    def test_macos_success_that_did_nothing_is_noticed(self):
        """Replicata: on macOS, Claude Code is signed in to Team and the personal login is parked. `security` reports
        success for a write that it didn't make. Switch to the personal account. Start over, this time with a delete
        that it didn't make.
        Expectata: the switch fails loudly both times. After the lost write, both logins are where they were.
        Resultata if red: Team's login is overwritten though it was never parked. Or the personal login stays in two
        places, where the first copy to be refreshed ends the other, and nothing says so."""
        for idle in ("write", "delete"):
            with self.subTest(idle=idle):
                h = Home()
                chain = Keychain(h.dir)
                before = {"Claude Code-credentials": json.dumps(claude_content("Claude Team", "ACTIVE-TEAM")),
                          chain.item(".claude-personal-parked"): json.dumps(claude_content("Claude plan", "PARKED-PERSONAL"))}
                chain.items.update(before)
                chain.idle.add(idle)
                with chain.env(h), self.assertRaises(AssertionError):
                    switch("Claude plan")
                self.assertEqual({name: chain.items[name] for name in before}, {
                    "write": before, "delete": {name: before[chain.item(".claude-personal-parked")] for name in before}}[idle])

    def test_missing_program_changes_nothing(self):
        """Replicata: Claude Code and Codex are signed in to Team, and no personal login is parked for
        either, so a switch needs a browser sign-in. Neither program can be found: `claude` is not on PATH
        and has no VS Code extension folder, and `codex` is not on PATH. Switch each to the personal account.
        Expectata: both switches fail loudly and both tools stay signed in to Team.
        Resultata if red: the click signs the tool out first and only then finds that it can't start a
        sign-in."""
        h = Home(codex=False)
        team = claude_login(h, ".claude", "Claude Team", "ACTIVE-TEAM")
        codex_team = codex_login(h, ".codex", "Codex Team", "ACTIVE-TEAM")
        with h.env():
            for service in ("Claude plan", "OpenAI Codex"):
                with self.subTest(service=service), self.assertRaises(AssertionError):
                    switch(service)
            found = stored(h, ".claude"), stored(h, ".codex", "auth.json")
        self.assertEqual(found, (team, codex_team))

    def test_login_a_running_session_refreshes_meanwhile_is_parked_as_refreshed(self):
        """Replicata: Claude Code and Codex are signed in to Team with a session of each running, and both
        personal logins are parked. Switch each to the personal account. While the dashboard checks the
        parked login, which can take a minute, the running session refreshes Team's login in the tool's
        own folder.
        Expectata: the Team login that gets parked is the refreshed one.
        Resultata if red: the copy from before the refresh is parked. Its refresh token no longer works, so
        switching back to Team needs a browser sign-in."""
        h = Home(codex=False)
        claude_login(h, ".claude", "Claude Team", "TEAM-1")
        claude_login(h, ".claude-personal-parked", "Claude plan", "PARKED-PERSONAL", EXPIRED)
        codex_login(h, ".codex", "Codex Team", "TEAM-1")
        codex_login(h, ".codex-personal-parked", "OpenAI Codex", "PARKED-PERSONAL")
        h._write_bin("claude", f"""#!{sys.executable}
import json, os
for folder, token in ((os.environ["CLAUDE_CONFIG_DIR"], "PERSONAL-2"), (os.environ["HOME"] + "/.claude", "TEAM-2")):
    path = os.path.join(folder, ".credentials.json")
    with open(path) as f:
        login = json.load(f)
    login["claudeAiOauth"].update(accessToken=token, refreshToken="R-" + token, expiresAt={FRESH})
    with open(path, "w") as f:
        json.dump(login, f)
""")
        h.fake_codex({".codex-personal-parked": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        real = os.path.join(h.bin, "codex-real")
        os.replace(os.path.join(h.bin, "codex"), real)
        h._write_bin("codex", f'#!/bin/sh\nsed -i.bak s/TEAM-1/TEAM-2/ "$HOME/.codex/auth.json"\nexec "{real}" "$@"\n')
        with h.env():
            for service in ("Claude plan", "OpenAI Codex"):
                switch(service)
            claude, codex = stored(h, ".claude-team-parked"), stored(h, ".codex-team-parked", "auth.json")
        self.assertEqual((claude["claudeAiOauth"]["refreshToken"], codex["tokens"]["refresh_token"]),
                         ("R-TEAM-2", "TEAM-2"))

    def test_login_refreshed_after_it_was_parked_is_not_overwritten(self):
        """Replicata: Claude Code is signed in to Team with a session running, and the personal login is parked. Switch to
        the personal account. Right after Team's login was parked, the session refreshes it in Claude Code's own folder,
        which ends the parked copy. Click again.
        Expectata: the first click fails loudly and leaves the refreshed login in use. The second one parks that.
        Resultata if red: the switch reports success, but Team's only working login is gone, and switching back takes a
        browser sign-in."""
        h = Home()
        claude_login(h, ".claude", "Claude Team", "TEAM-1")
        claude_login(h, ".claude-personal-parked", "Claude plan", "PERSONAL")
        write, tokens = guts.JsonFile.write, lambda: [(stored(h, f) or {}).get("claudeAiOauth", {}).get("accessToken")
                                                      for f in (".claude", ".claude-team-parked", ".claude-personal-parked")]

        def write_and_refresh(file, content):
            write(file, content)
            if "team-parked" in file.path:
                claude_login(h, ".claude", "Claude Team", "TEAM-2")
        with h.env(), mock.patch.object(guts.JsonFile, "write", write_and_refresh):
            with self.assertRaises(AssertionError):
                switch("Claude plan")
            refused = tokens()
            switch("Claude plan")
            self.assertEqual((refused[0], refused[2], tokens()), ("TEAM-2", "PERSONAL", ["PERSONAL", "TEAM-2", None]))

    def test_claude_switch_swaps_the_parked_login_in(self):
        """Replicata: Claude Code is signed in to Team. Its own folder, ~/.claude, also holds an MCP server's
        tokens. The personal account's login is parked. Switch to the personal account.
        Expectata: Claude Code's folder holds the personal login and still the MCP tokens. Team's login is
        parked, the personal parking spot is empty, and the page then highlights the personal rows instead of Team's.
        ~/.claude.json, which Claude Code itself keeps up to date, stays as it was, naming Team.
        Resultata if red: every switch needs a browser sign-in (as before Dec 20), a login is lost, exists
        in two places, the MCP tokens go, or the highlight stays put, as if the click had done nothing."""
        h = Home()
        team = claude_login(h, ".claude", "Claude Team", "ACTIVE-TEAM", mcpOAuth={"server": "kept"})
        personal = claude_login(h, ".claude-personal-parked", "Claude plan", "PARKED-PERSONAL")
        config = json.dumps({"numStartups": 7, "oauthAccount": {"organizationUuid": guts.CLAUDE_LOGINS["Claude Team"].org}})
        Path(h.dir, ".claude.json").write_text(config)
        with h.env(), mock.patch.object(guts, "now", return_value=NOW):
            handler = golemetry.make_handler(cards(), NOW)
            before = highlighted(handler)
            self.assertEqual(click(handler, "Claude plan"), (204, ""))
            after = highlighted(handler)
            active = stored(h, ".claude")
            parked = stored(h, ".claude-team-parked"), stored(h, ".claude-personal-parked")
            self.assertEqual(Path(h.dir, ".claude.json").read_text(), config)
        self.assertEqual(active, {**personal, "mcpOAuth": {"server": "kept"}})
        self.assertEqual(parked, ({"claudeAiOauth": team["claudeAiOauth"]}, None))
        self.assertEqual((before, after), ({"Team Fable", "Team non-Fable"}, {"Claude Fable", "Claude non-Fable"}))

    def test_codex_switch_swaps_the_parked_login_in(self):
        """Replicata: Codex is signed in to Team (~/.codex/auth.json) and the personal account's login is
        parked. Its app-server answers for the personal account when started in the parking folder. Switch
        to the personal account.
        Expectata: ~/.codex/auth.json is the personal login, Team's login is parked, and the personal
        parking spot is empty. The parked login was checked with one app-server run in its own folder.
        Resultata if red: every switch needs a browser sign-in, or a login is lost or duplicated."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal-parked": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        team = codex_login(h, ".codex", "Codex Team", "ACTIVE-TEAM")
        personal = codex_login(h, ".codex-personal-parked", "OpenAI Codex", "PARKED-PERSONAL")
        with h.env(), mock.patch.object(guts, "now", return_value=NOW):
            handler = golemetry.make_handler(cards(), NOW)
            before = highlighted(handler)
            self.assertEqual(click(handler, "OpenAI Codex"), (204, ""))
            found = [stored(h, f, "auth.json") for f in (".codex", ".codex-team-parked", ".codex-personal-parked")]
            runs, after = h.codex_runs(), highlighted(handler)
        self.assertEqual(found, [personal, team, None])
        self.assertEqual((runs, before, after), ([".codex-personal-parked"], {"Team Codex"}, {"Codex"}))

    def test_first_switch_signs_in_and_finishes_by_itself(self):
        """Replicata: Claude Code and Codex are signed in to Team. Claude Code's own folder also holds an MCP server's
        tokens. No personal login is parked for either, and the parking folders don't exist. Click the switch on
        each personal row and sign in in the browser.
        Expectata: each sign-in is for the personal account alone (the sign-in page would otherwise offer both, which share
        an email address) and runs in that account's parking folder, which only its owner can look into, while the tool
        still has Team's login. Then the tool has the new personal login, Team's is parked, the MCP tokens are still there,
        and the page highlights the personal rows.
        Resultata if red: the tool is signed out until the sign-in is done, or for good if it never is. Or the page
        doesn't notice when it is done, as if the click had done nothing."""
        h = Home(codex=False)
        codex_refusing(h, SIGNED_OUT)
        os.rmdir(os.path.join(h.dir, ".codex-personal-parked"))
        team = claude_login(h, ".claude", "Claude Team", "TEAM", mcpOAuth={"server": "kept"})
        codex_team = codex_login(h, ".codex", "Codex Team", "TEAM")
        new, codex_new = claude_content("Claude plan", "NEW"), codex_content("OpenAI Codex", "NEW")
        logs = [sign_in_program(h, "claude", new), sign_in_program(h, "codex", codex_new)]
        with h.env(), mock.patch.object(guts, "now", return_value=NOW):
            handler = golemetry.make_handler(cards(), NOW)
            for service in ("Claude plan", "OpenAI Codex"):
                self.assertEqual(click(handler, service), (204, ""))
            [[_, claude_args, *claude_seen]], [[_, codex_args, *codex_seen]] = (log() for log in logs)
            found = [stored(h, f) for f in (".claude", ".claude-team-parked", ".claude-personal-parked")]
            codex_found = [stored(h, f, "auth.json") for f in (".codex", ".codex-team-parked", ".codex-personal-parked")]
            marked = highlighted(handler)
            modes = [stat.S_IMODE(os.stat(Path(h.dir, f + "-personal-parked")).st_mode) for f in (".claude", ".codex")]
        self.assertEqual(modes, [0o700] * 2)
        self.assertEqual((claude_seen, codex_seen), ([".claude-personal-parked", team], [".codex-personal-parked", codex_team]))
        self.assertIn(guts.CLAUDE_LOGINS["Claude plan"].org, " ".join(claude_args))
        self.assertIn(guts.CODEX_LOGINS["OpenAI Codex"].account, " ".join(codex_args))
        self.assertEqual(found, [{**new, "mcpOAuth": {"server": "kept"}}, {"claudeAiOauth": team["claudeAiOauth"]}, None])
        self.assertEqual(codex_found, [codex_new, codex_team, None])
        self.assertEqual(marked, {"Claude Fable", "Claude non-Fable", "Codex"})

    def test_parked_login_that_no_longer_works_is_made_again(self):
        """Replicata: Claude Code and Codex are signed in to Team. Both personal logins have been parked for more than four
        weeks and have run out. Claude Code stored its login's end date beside it. ChatGPT refuses the Codex one,
        which codex 0.177.3 reports as an internal error with a 401 in it. Click the switch on each personal row
        and sign in in the browser.
        Expectata: one sign-in for each, after which both tools have the new personal logins.
        Resultata if red: a switch back after a few weeks fails and has to be repaired in a terminal."""
        h = Home(codex=False)
        codex_refusing(h, RAN_OUT)
        claude_login(h, ".claude", "Claude Team", "TEAM")
        codex_login(h, ".codex", "Codex Team", "TEAM")
        claude_login(h, ".claude-personal-parked", "Claude plan", "OLD", EXPIRED, EXPIRED)
        codex_login(h, ".codex-personal-parked", "OpenAI Codex", "OLD")
        new, codex_new = claude_content("Claude plan", "NEW"), codex_content("OpenAI Codex", "NEW")
        logs = [sign_in_program(h, "claude", new), sign_in_program(h, "codex", codex_new)]
        with h.env():
            for service in ("Claude plan", "OpenAI Codex"):
                switch(service)
            found, sign_ins = (stored(h, ".claude"), stored(h, ".codex", "auth.json")), [len(log()) for log in logs]
        self.assertEqual((found, sign_ins), ((new, codex_new), [1, 1]))

    def test_codex_sign_in_given_up_once_can_be_done_later(self):
        """Replicata: Codex is signed in to Team. A sign-in for the personal account was given up, which left its parking
        folder empty. Click the switch on the personal row and sign in this time.
        Expectata: one sign-in, after which Codex has the personal login.
        Resultata if red: a sign-in given up once has to be repaired in a terminal."""
        h = Home(codex=False)
        codex_refusing(h, SIGNED_OUT)
        codex_login(h, ".codex", "Codex Team", "TEAM")
        new = codex_content("OpenAI Codex", "NEW")
        log = sign_in_program(h, "codex", new)
        with h.env():
            switch("OpenAI Codex")
            found, sign_ins = stored(h, ".codex", "auth.json"), len(log())
        self.assertEqual((found, sign_ins), (new, 1))

    def test_unfinished_sign_in_changes_nothing_and_blocks_nothing(self):
        """Replicata: Claude Code is signed in to Team and nothing is parked. Click the switch on the personal row and
        leave the sign-in page alone. Click it again, in another tab, and sign in this time.
        Expectata: the second click switches while the first is still waiting. When the time allowed for a sign-in is up,
        the first one's program is stopped, leaving no login behind, and its click fails. Claude Code keeps the login from
        the second.
        Resultata if red: after an abandoned sign-in the switch does nothing for minutes, or a program waits for
        the browser forever."""
        h = Home()
        claude_login(h, ".claude", "Claude Team", "TEAM")
        new = claude_content("Claude plan", "NEW")
        # The first sign-in waits, the second finds the mark that the first one left.
        log = sign_in_program(h, "claude", new, before=f"""
try:
    open({os.path.join(h.dir, "waiting")!r}, "x").close()
    time.sleep(60)
except FileExistsError:
    pass""")
        outcomes = []
        with h.env(), mock.patch.object(guts, "SIGN_IN_TIMEOUT_S", 5):
            handler = golemetry.make_handler()
            abandoned = threading.Thread(target=lambda: outcomes.append(click(handler, "Claude plan")))
            abandoned.start()
            wait_for(Path(h.dir, "waiting").exists)
            second = click(handler, "Claude plan")
            still_waiting = abandoned.is_alive()
            abandoned.join()
            found = stored(h, ".claude"), stored(h, ".claude-personal-parked")
            pid = log()[0][0]
        self.assertEqual((second, still_waiting, found), ((204, ""), True, (new, None)))
        self.assertEqual(outcomes[0][0], 500)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_moved_logins_are_private(self):
        """Replicata: new files are readable by everybody unless the program says otherwise (umask 022, the default).
        Claude Code and Codex are signed in to Team and the personal logins are parked. Switch both.
        Expectata: only their owner can read the four login files the switches wrote, or look into the two parking
        folders they made.
        Resultata if red: other users of the computer can copy the logins."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal-parked": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        claude_login(h, ".claude", "Claude Team", "TEAM")
        codex_login(h, ".codex", "Codex Team", "TEAM")
        claude_login(h, ".claude-personal-parked", "Claude plan", "PERSONAL")
        codex_login(h, ".codex-personal-parked", "OpenAI Codex", "PERSONAL")
        umask = os.umask(0o022)
        try:
            with h.env():
                for service in ("Claude plan", "OpenAI Codex"):
                    switch(service)
                modes = {p: stat.S_IMODE(os.stat(Path(h.dir, p)).st_mode) for p in (
                    ".claude/.credentials.json", ".claude-team-parked/.credentials.json", ".claude-team-parked",
                    ".codex/auth.json", ".codex-team-parked/auth.json", ".codex-team-parked")}
        finally:
            os.umask(umask)
        self.assertEqual({p: oct(mode) for p, mode in modes.items()},
                         {p: oct(0o600 if p.endswith("json") else 0o700) for p in modes})

    def test_login_of_an_unknown_account_stays_put(self):
        """Replicata: Claude Code is signed in to an organization that isn't in the settings, and Codex with an API
        key, which belongs to no ChatGPT account. The personal logins are parked. Switch each to the personal account.
        Expectata: both switches fail loudly and all four logins stay where they were.
        Resultata if red: a login with no parking spot of its own is overwritten and lost."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal-parked": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        other = claude_content("Claude Team", "ACTIVE-OTHER")
        other["claudeAiOauth"]["organizationUuid"] = "some-other-organization"
        store(h, ".claude", other)
        key = store(h, ".codex", {"OPENAI_API_KEY": "sk-not-real", "tokens": None}, "auth.json")
        parked = claude_login(h, ".claude-personal-parked", "Claude plan", "PARKED-PERSONAL")
        codex_parked = codex_login(h, ".codex-personal-parked", "OpenAI Codex", "PARKED-PERSONAL")
        with h.env():
            with self.assertRaises(AssertionError) as ctx:
                switch("Claude plan")
            with self.assertRaises(AssertionError):
                switch("OpenAI Codex")
            found = stored(h, ".claude"), stored(h, ".claude-personal-parked")
            codex_found = stored(h, ".codex", "auth.json"), stored(h, ".codex-personal-parked", "auth.json")
        self.assertIn("some-other-organization", str(ctx.exception))
        self.assertEqual((found, codex_found), ((other, parked), (key, codex_parked)))

    def test_login_that_cannot_be_parked_stays_in_use(self):
        """Replicata: Claude Code and Codex are signed in to Team and the personal logins are parked. Where Team's two
        parking folders would go there are files. Switch each to the personal account.
        Expectata: both switches fail loudly, and all four logins are where they were.
        Resultata if red: Team's login is overwritten before its parked copy is safe, and is lost."""
        h = Home(codex=False)
        h.fake_codex({".codex-personal-parked": codex_reply("OpenAI Codex", CODEX_FIXTURE)})
        logins = [claude_login(h, ".claude", "Claude Team", "TEAM"), claude_login(h, ".claude-personal-parked", "Claude plan", "P"),
                  codex_login(h, ".codex", "Codex Team", "TEAM"), codex_login(h, ".codex-personal-parked", "OpenAI Codex", "P")]
        for name in (".claude-team-parked", ".codex-team-parked"):
            Path(h.dir, name).touch()
        with h.env():
            for service in ("Claude plan", "OpenAI Codex"):
                with self.subTest(service=service), self.assertRaises(AssertionError):
                    switch(service)
            found = [stored(h, ".claude"), stored(h, ".claude-personal-parked"),
                     stored(h, ".codex", "auth.json"), stored(h, ".codex-personal-parked", "auth.json")]
        self.assertEqual(found, logins)

    def test_dead_parked_login_changes_nothing(self):
        """Replicata: the parked personal login has expired, and Claude Code, asked in the parking folder,
        can't refresh it. Switch to the personal account.
        Expectata: the switch fails loudly, having asked Claude Code once in the parking folder. Claude
        Code stays signed in to Team and nothing is moved.
        Resultata if red: a dead login replaces the working one, and Claude Code is left signed out."""
        h = Home()
        team = claude_login(h, ".claude", "Claude Team", "ACTIVE-TEAM")
        dead = claude_login(h, ".claude-personal-parked", "Claude plan", "PARKED-PERSONAL", EXPIRED)
        exe = h.fake_claude({})
        with h.env():
            with self.assertRaises(AssertionError):
                switch("Claude plan")
            found = stored(h, ".claude"), stored(h, ".claude-personal-parked"), stored(h, ".claude-team-parked")
            runs = h.claude_runs()
        self.assertEqual(found, (team, dead, None))
        self.assertEqual(runs, [[exe, os.path.join(h.dir, ".claude-personal-parked")]])

    def test_switch_to_the_account_already_in_use_is_refused(self):
        """Replicata: Claude Code and Codex are signed in to Team, and a stale copy of each Team login sits in
        Team's parking spot, Claude Code's due for a refresh. Switch each to Team.
        Expectata: both switches fail loudly, both tools' logins are untouched, and neither program was started on a
        stale copy.
        Resultata if red: the login in use is replaced by the stale copy, whose refresh token no longer
        works. Or using that token again ends the login in use too."""
        h = Home(codex=False)
        h.fake_codex({".codex-team-parked": codex_reply("Codex Team", CODEX_FIXTURE)})
        h.fake_claude({".claude-team-parked": "REFRESHED"})
        team = claude_login(h, ".claude", "Claude Team", "ACTIVE-TEAM")
        codex_team = codex_login(h, ".codex", "Codex Team", "ACTIVE-TEAM")
        claude_login(h, ".claude-team-parked", "Claude Team", "STALE-TEAM", EXPIRED)
        codex_login(h, ".codex-team-parked", "Codex Team", "STALE-TEAM")
        with h.env():
            for service in ("Claude Team", "Codex Team"):
                with self.subTest(service=service), self.assertRaises(AssertionError):
                    switch(service)
            found = stored(h, ".claude"), stored(h, ".codex", "auth.json")
            started = [name for name in ("claude.log", "codex.log") if Path(h.dir, name).exists()]
        self.assertEqual((found, started), ((team, codex_team), []))

    def test_each_row_has_a_switch_and_only_the_other_accounts_are_live(self):
        """Replicata: a page with both Claude accounts, both Codex accounts and Copilot, where the tools
        are on Claude Team and the personal Codex account. Separately, the public page of the same cards.
        Expectata: every row carries a switch. It posts to its own account's route on the rows of the
        accounts not in use, and posts nothing on the rows of the accounts in use and of Copilot, which
        has one account. The public page carries no switch.
        Resultata if red: there is nothing to click, a click switches to the wrong account, or a visitor
        to the public page can change which account the tools use."""
        week = quals.OutputQuals.codex_week
        cards = [quals.OutputQuals.claude_card(s, 30, 10) for s in ("Claude plan", "Claude Team")]
        cards += [week("OpenAI Codex", 5), week("Codex Team", 6),
                  guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 1.0, None)], NOW)]
        active = {"Claude Team", "OpenAI Codex"}
        page = guts.html_page(cards, at=NOW, active=active)
        routes = {}
        for service in (c.service for c in cards):
            rows = quals.OutputQuals.service_rows(page, service) if service != "GitHub Copilot" else {
                k: v for k, v in quals.OutputQuals.rows(page).items() if k == "Copilot"}
            self.assertTrue(rows, service)
            for row in rows.values():
                self.assertEqual(row.count('class="benefits-badge switch'), 1, service)
            routes[service] = {m for row in rows.values() for m in re.findall(r'data-switch="([^"]+)"', row)}
        self.assertEqual(routes, {"Claude plan": {"/switch/Claude%20plan"}, "Claude Team": set(),
                                  "OpenAI Codex": set(), "Codex Team": {"/switch/Codex%20Team"},
                                  "GitHub Copilot": set()})
        public = guts.html_page(cards, at=NOW, active=active, public_url="https://example.com/")
        self.assertNotIn("/switch/", public)

    def test_only_a_switch_that_does_something_stands_out(self):
        """Replicata: Claude Code is signed in to Team. Look at the switches on the personal row, on Team's and on
        Copilot's, which has one account.
        Expectata: the personal row's, the one to click, has that row's color and bolder arrows. The other two are as gray as
        the row's other pills with nothing to report.
        Resultata if red: the most prominent switch is one that does nothing when clicked (as on Dec 21)."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 30, 10), quals.OutputQuals.claude_card("Claude Team", 30, 10),
                               guts.Card("GitHub Copilot", [guts.Window("premium_interactions", 1.0, None)], NOW)],
                              at=NOW, active={"Claude Team"})
        # Served, not opened as a file, where no switch can be clicked.
        _, dom = quals.browser_session(page.replace("</script>", """
          const look = el => (({backgroundColor, color, opacity}) => [backgroundColor, color, opacity])(getComputedStyle(el));
          document.body.dataset.seen = JSON.stringify([...document.querySelectorAll(".row")].map(row => [
            row.querySelector(".name").textContent, look(row.querySelector(".switch")), look(row.querySelector(".extra-usage")),
            getComputedStyle(row.querySelector("summary")).color, parseFloat(getComputedStyle(row.querySelector(".switch svg")).strokeWidth)]));
        </script>"""), NOW, 1)
        rows = {label: looks for label, *looks in json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1]))}
        live, gray, dot, stroke = rows["Claude Fable"]
        self.assertEqual(live[1:], [dot, "1"])
        for label in ("Team Fable", "Team non-Fable", "Copilot"):
            self.assertEqual(rows[label][0], gray, label)
            self.assertGreater(stroke, rows[label][3], label)

    def test_page_opened_as_a_file_has_no_live_switch(self):
        """Replicata: save the page and open it as a file, where there is no server to post to.
        Expectata: its switches can't be clicked. Resultata if red: a click pulses, fails and turns the switch red."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 30, 10)], at=NOW)
        self.assertEqual([len(re.findall(r'<button [^>]*data-switch=[^>]*' + state, quals.browser_dom(page, NOW))) for state in ("", "disabled")],
                         [2, 2])

    def test_switch_route_needs_the_local_header_and_redraws(self):
        """Replicata: Claude Code is signed in to Team and the personal login is parked. POST /switch/Claude%20plan to the
        local server without its X-Refresh header, then with it, then POST a route for a service that has one account.
        Expectata: 403 and no switch, then 204 after a switch to Claude plan, which the page then shows, then 404.
        Resultata if red: any web page open in the browser could switch the tools' account, or the click
        does nothing."""
        send = quals.OutputQuals.send_bytes
        h = Home()
        claude_login(h, ".claude", "Claude Team", "TEAM")
        claude_login(h, ".claude-personal-parked", "Claude plan", "PERSONAL")
        token = lambda: stored(h, ".claude")["claudeAiOauth"]["accessToken"]
        with h.env(), mock.patch.object(guts, "now", return_value=NOW):
            handler = golemetry.make_handler(cards(), NOW)
            bare = send(handler, b"POST /switch/Claude%20plan HTTP/1.0\r\n\r\n")[0], token(), highlighted(handler)
            ok = send(handler, b"POST /switch/Claude%20plan HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")[0], token(), highlighted(handler)
            other = send(handler, b"POST /switch/GitHub%20Copilot HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")[0]
        self.assertEqual(bare, (403, "TEAM", {"Team Fable", "Team non-Fable"}))
        self.assertEqual(ok, (204, "PERSONAL", {"Claude Fable", "Claude non-Fable"}))
        self.assertEqual(other, 404)

    def test_switches_run_one_at_a_time(self):
        """Replicata: Claude Code is signed out and both its logins are parked, long enough that Claude Code has to refresh
        them, which takes it a while. Click the switch on the row of one account, and on another account's row (or
        in a second tab) before the first switch is done.
        Expectata: the second switch starts only once the first is over. Each login ends up in one place: Team's, the last
        one asked for, in Claude Code's own folder, and the personal one parked.
        Resultata if red: two switches move the same tool's logins at once, and one login ends up lost or
        in two places."""
        h = Home()
        for folder, service, token in ((".claude-personal-parked", "Claude plan", "PERSONAL"),
                                       (".claude-team-parked", "Claude Team", "TEAM")):
            claude_login(h, folder, service, token, EXPIRED)
        log, go = Path(h.dir, "refreshes"), Path(h.dir, "go")
        log.touch()
        h._write_bin("claude", f"""#!{sys.executable}
import json, os, time
folder = os.environ["CLAUDE_CONFIG_DIR"]
with open({str(log)!r}, "a") as f:
    f.write(os.path.basename(folder) + "\\n")
while not os.path.exists({str(go)!r}):
    time.sleep(0.02)
path = os.path.join(folder, ".credentials.json")
with open(path) as f:
    login = json.load(f)
login["claudeAiOauth"]["expiresAt"] = {FRESH}
with open(path, "w") as f:
    json.dump(login, f)
""")
        replies = []
        with h.env():
            handler = golemetry.make_handler()
            clicks = [threading.Thread(target=lambda s=s: replies.append(click(handler, s))) for s in ("Claude plan", "Claude Team")]
            try:
                clicks[0].start()
                wait_for(log.read_text)
                clicks[1].start()
                time.sleep(0.5)
                self.assertEqual(log.read_text().split(), [".claude-personal-parked"])
            finally:
                go.touch()
                for thread in clicks:
                    thread.join()
            folders = (".claude", ".claude-personal-parked", ".claude-team-parked")
            tokens = [(stored(h, f) or {"claudeAiOauth": {"accessToken": None}})["claudeAiOauth"]["accessToken"] for f in folders]
        self.assertEqual((replies, tokens), ([(204, "")] * 2, ["TEAM", "PERSONAL", None]))

    def test_click_in_the_browser_switches_and_shows_it(self):
        """Replicata: Claude Code is signed in to Team and the personal login is parked. Open the dashboard in a browser
        and click the switch on a personal row.
        Expectata: Claude Code has the personal login, and the page comes to mark the personal rows as the ones in use.
        Resultata if red: the click does nothing that anybody can see (as reported on Dec 21)."""
        h = Home()
        claude_login(h, ".claude", "Claude Team", "TEAM")
        personal = claude_login(h, ".claude-personal-parked", "Claude plan", "PERSONAL")
        plain = guts.html_page

        def clicking(*args, **kwargs):
            """The page, whose switch is clicked as soon as it is first opened."""
            return quals.freeze_clock(plain(*args, **kwargs).replace("</script>", """
              if (!history.state?.started) {
                history.replaceState({started: true}, "");
                document.querySelector("[data-switch*=plan]").click();
              }
            </script>"""), NOW)

        with h.env(), mock.patch.object(guts, "now", return_value=NOW), mock.patch.object(guts, "html_page", clicking):
            handler = golemetry.make_handler(cards(), NOW)
            before = highlighted(handler)
            with quals.serving(handler) as url:
                dom = quals.chrome_dom(url, "--virtual-time-budget=3000")
            found = stored(h, ".claude")
        self.assertEqual(before, {"Team Fable", "Team non-Fable"})
        self.assertEqual((found, marked(dom)), (personal, {"Claude Fable", "Claude non-Fable"}))

    def test_refused_switch_says_why(self):
        """Replicata: Claude Code is signed in to an organization that isn't in the settings. Click the
        switch on the personal account's row.
        Expectata: the reason, which names that organization, reaches the terminal and the server's reply,
        and the page then shows it in the clicked button's tooltip.
        Resultata if red: the button turns red and nothing anywhere says why."""
        h = Home()
        other = claude_login(h, ".claude", "Claude Team", "ACTIVE-OTHER")
        other["claudeAiOauth"]["organizationUuid"] = "some-other-organization"
        Path(h.dir, ".claude", ".credentials.json").write_text(json.dumps(other))
        card = quals.OutputQuals.claude_card("Claude plan", 30, 10)
        with h.env(), mock.patch.object(guts, "now", return_value=NOW), \
                contextlib.redirect_stderr(io.StringIO()) as terminal:
            handler = golemetry.make_handler([card], NOW)
            code, _, reply = quals.OutputQuals().send(
                handler, b"POST /switch/Claude%20plan HTTP/1.0\r\nX-Refresh: 1\r\n\r\n")
        self.assertEqual(code, 500)
        self.assertIn("some-other-organization", terminal.getvalue())
        self.assertIn("some-other-organization", reply)
        page = guts.html_page([card], at=NOW).replace("</script>", f"""
          window.fetch = async () => new Response({json.dumps(reply)}, {{status: 500}});
          const [button] = document.querySelectorAll("[data-switch]");
          button.click();
          const tip = document.querySelector("[role=tooltip]");
          setTimeout(() => document.body.dataset.shown = tip.hidden ? "" : tip.textContent, 100);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn("some-other-organization", re.search(r"<body [^>]*data-shown=\"([^\"]*)\"", dom)[1])

    def test_refusal_outlives_a_reload(self):
        """Replicata: the personal account has two rows, Fable and non-Fable. Click the switch on one of them. While the
        server is busy with that, refresh another account's row, which works and makes the page reload once nothing is
        pending. Then the server refuses the switch.
        Expectata: until the server answers, the switches of both rows are out of action. After the reload both are
        marked, their tooltips give the reason, and both can be clicked again.
        Resultata if red: the reload wipes the reason, and the click looks like it did nothing."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 30, 10), quals.OutputQuals.codex_week("OpenAI Codex", 5)],
                              at=NOW).replace("</script>", """
          const switches = [...document.querySelectorAll("[data-switch^='/switch/Claude']")];
          if (!history.state?.started) {
            history.replaceState({started: true}, "");
            const reply = (delay, ...response) => new Promise(done => setTimeout(done, delay, new Response(...response)));
            window.fetch = path => path.startsWith("/switch/") ? reply(300, "no such luck", {status: 500})
              : path.startsWith("/refresh/") ? reply(100, null, {status: 204}) : reply(100, "", {status: 200});
            switches[0].click();
            document.querySelector("[data-refresh*=Codex]").click();
            history.replaceState({...history.state, meanwhile: switches.map(b => b.disabled)}, "");
          } else {
            document.body.dataset.seen = JSON.stringify([history.state.meanwhile, switches.map(
              b => [b.classList.contains("is-switch-error"), b.dataset.tip, b.disabled])]);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        seen = json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1]))
        self.assertEqual(seen, [[True, True], [[True, "no such luck", False]] * 2])

    def test_switch_shows_while_a_poll_is_under_way(self):
        """Replicata: come back to the dashboard after a while, so that it reads all accounts, and one of them takes its time.
        Meanwhile click the switch on Claude's row, which works at once.
        Expectata: the page reloads at once, which moves the highlight.
        Resultata if red: the login is switched and the page still marks the other account until the last answer is in.
        The click looks like it did nothing."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 30, 10)], at=NOW,
                              fetched={"Claude plan": NOW - dt.timedelta(seconds=guts.POLL_S)}).replace("<script>", """<script>
          const posts = [];
          window.fetch = async path => {
            posts.push(path);
            return path === "/poll" ? new Promise(() => {}) : new Response(null, {status: 204});
          };""", 1).replace("</script>", """
          if (!history.state?.started) {
            history.replaceState({started: true}, "");
            document.querySelector("[data-switch]").click();
            history.replaceState({...history.state, posts}, "");
          } else {
            document.body.dataset.seen = JSON.stringify(history.state.posts);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn("data-seen", dom)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])),
                         ["/poll", guts.switch_path("Claude plan")])

    def test_two_switches_show_together(self):
        """Replicata: click the switch on Claude's row and then the one on Codex's. The server is done with the first while it
        still works on the second.
        Expectata: the first button stays out of action until the second switch is done too. Then the page reloads.
        Resultata if red: the first switch looks like it did nothing, and a second click on it is refused. Or the page forgets
        the second one, and that one looks like it did nothing, for up to five minutes."""
        page = guts.html_page([quals.OutputQuals.claude_card("Claude plan", 30, 10), quals.OutputQuals.codex_week("OpenAI Codex", 5)],
                              at=NOW).replace("</script>", """
          const pair = ["Claude", "Codex"].map(tool => document.querySelector(`[data-switch*=${tool}]`));
          if (!history.state?.started) {
            history.replaceState({started: true}, "");
            window.fetch = path => new Promise(done =>
              setTimeout(done, path.includes("Claude") ? 100 : 400, new Response(null, {status: 204})));
            for (const button of pair) button.click();
            setTimeout(() => history.replaceState({...history.state, meanwhile: pair.map(b => b.disabled)}, ""), 250);
          } else {
            document.body.dataset.seen = JSON.stringify(history.state.meanwhile ?? null);
          }
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn("data-seen", dom)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])), [True, True])

    def test_reason_for_a_refusal_goes_with_its_switch(self):
        """Replicata: a switch to the personal account is refused, because Claude Code is signed in to an unknown one. Sign in
        to the personal account in Claude Code itself, so that its row has no live switch any more. Then switch to Team.
        Expectata: the personal row's switch is an ordinary one.
        Resultata if red: it is red again, with a reason that no longer holds."""
        both = [quals.OutputQuals.claude_card(s, 30, 10) for s in guts.CLAUDE_LOGINS]
        steps = [guts.html_page(both, at=NOW, active=active) for active in ((), {"Claude plan"}, {"Claude Team"})]
        script = """
          const step = history.state?.step ?? 0;
          history.replaceState({...history.state, step: step + 1}, "");
          if (step === 0) window.fetch = async () => new Response("not in the settings", {status: 500});
          const mark = document.querySelector("[data-switch*=plan]");
          if (step === 0) mark.click();
          if (step < 2) setTimeout(() => location.reload(), 200);
          else document.body.dataset.seen = JSON.stringify([mark.classList.contains("is-switch-error"), mark.dataset.tip]);
        </script>"""

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path != "/":
                    self.send_error(404)
                    return
                body = pages.pop(0).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        with quals.once_focused(quals.freeze_clock(steps[0].replace("</script>", script), NOW)) as first, quals.serving(Handler) as url:
            pages = [first, *(quals.freeze_clock(step.replace("</script>", script), NOW) for step in steps[1:])]
            dom = quals.chrome_dom(url, "--virtual-time-budget=2000")
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])), [False, guts.L["switch_to"]])

    def lapsed(self):
        """A home in which the dashboard's own Team logins, for Claude and for Codex, have run out, while Claude Code and Codex
        have personal ones. Also what reads the log of each tool's browser sign-ins, which work."""
        h = Home(codex=False, team=False)
        h.write_login(guts.CLAUDE_LOGINS["Claude Team"].config_dir, "OLD", "Claude Team", EXPIRED, EXPIRED)
        codex_refusing(h, RAN_OUT, "Codex Team", guts.CODEX_LOGINS["Codex Team"].home)
        codex_login(h, guts.CODEX_LOGINS["Codex Team"].home, "Codex Team", "OLD")
        claude_login(h, ".claude", "Claude plan", "IN-USE")
        codex_login(h, ".codex", "OpenAI Codex", "IN-USE")
        return h, [sign_in_program(h, "claude", claude_content("Claude Team", "FAKE-TEAM")),
                   sign_in_program(h, "codex", codex_content("Codex Team", "NEW"))]

    def test_login_that_ran_out_offers_the_command_that_renews_it(self):
        """Replicata: the dashboard's own Team logins, for Claude and for Codex, have run out since their last reading.
        Refresh both rows. Open the page in a browser 390 pixels wide. Click the command on each, run what that copies in
        a terminal, sign in in the browser, and refresh again.
        Expectata: both entries are gray, with one command on top of each, as wide as the bar, and no other row affected.
        The button that runs the command is on its left end and covers none of its text.
        Their triangles and refresh buttons can still be clicked, and Tab stops at nothing that is under the command. A click
        on a command turns its icon into a check mark. The commands work as they are. After them the rows have new readings,
        and no command.
        Resultata if red: the way to get a row back has to be dug out of an error message, or doesn't work."""
        h, logs = self.lapsed()
        lapsed = ("Claude Team", "Codex Team")
        labels = {"Team Fable", "Team non-Fable", "Team Codex"}
        with h.env(), mock.patch.object(guts, "now", return_value=NOW), mock.patch.object(guts, "fetch_json", fake_fetch):
            handler = golemetry.make_handler(cards(), NOW)
            page = lambda: quals.OutputQuals().send(handler, b"GET / HTTP/1.0\r\n\r\n")[2]
            for service in lapsed:
                self.assertEqual(post(handler, guts.refresh_path(service)), (204, ""))
            _, dom = quals.browser_session(page().replace("</script>", """
              document.querySelector("main").style.width = "390px";
              const copied = [], seen = {};
              Object.defineProperty(navigator, "clipboard", {value: {writeText: async text => { copied.push(text); }}});
              const hit = el => {
                const {left, top, width, height} = el.getBoundingClientRect();
                return document.elementFromPoint(left + width / 2, top + height / 2);
              };
              const between = (button, command) => {
                const [b, all, text] = [button, command, command.querySelector("code")].map(el => el.getBoundingClientRect());
                return all.left < b.left && b.right <= text.left && all.top <= b.top && b.bottom <= all.bottom;
              };
              for (const row of document.querySelectorAll(".row")) {
                row.scrollIntoView({block: "center"});
                const command = row.querySelector(".sign-in");
                command?.click();
                seen[row.querySelector(".name").textContent] = [
                  command !== null,
                  getComputedStyle(row.querySelector(".row-head")).filter.includes("grayscale"),
                  command !== null && [...row.querySelectorAll("a, button, summary, [tabindex]")].every(
                    stop => !stop.checkVisibility({visibilityProperty: true}) || stop.contains(hit(stop))),
                  hit(row.querySelector(".row-meter")).closest(".sign-in") !== null,
                  command?.offsetWidth === row.querySelector(".row-meter").offsetWidth,
                  command !== null && between(row.querySelector("[data-switch^='/sign-in/']"), command),
                  [".refresh-btn", "summary"].every(s => hit(row.querySelector(s)).closest(s) !== null)];
              }
              const drawn = part => [...document.querySelectorAll(".sign-in svg > " + part)].map(e => getComputedStyle(e).display !== "none");
              setTimeout(() => document.body.dataset.seen = JSON.stringify([seen, copied, drawn("polyline"), drawn("g")]), 100);
            </script>"""), NOW, 1)
            seen, copied, checks, icons = json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1]))
            self.assertEqual((checks, icons), ([True] * len(copied), [False] * len(copied)))
            for command in dict.fromkeys(copied):
                subprocess.run(["sh", "-c", command], check=True, timeout=30)
            for service in lapsed:
                self.assertEqual(post(handler, guts.refresh_path(service)), (204, ""))
            after, sign_ins = page(), [len(log()) for log in logs]
        rows = quals.OutputQuals.rows(after)
        self.assertEqual(seen, {label: [label in labels] * 6 + [True] for label in rows})
        self.assertEqual((len(set(copied)), sign_ins), (2, [1, 1]))
        for label in labels:
            self.assertNotIn("is-error", rows[label])
            self.assertNotIn("sign-in", rows[label])

    def test_click_renews_a_login_that_ran_out(self):
        """Replicata: the dashboard's own Team logins, for Claude and for Codex, have run out. Open the page in a browser. On one
        row of each account, click the button at the left end of the command, and sign in in the browser.
        Expectata: one sign-in per click, for that account alone, in the dashboard's own folder for it. The page comes to show
        new readings, and no command. Claude Code and Codex still have the logins they had.
        Resultata if red: whoever wants a row back has to paste a command into a terminal."""
        h, logs = self.lapsed()
        plain = guts.html_page

        def clicking(*args, **kwargs):
            """The page. As soon as it is first opened, the first button for each sign-in on it is clicked."""
            return quals.freeze_clock(plain(*args, **kwargs).replace("</script>", """
              if (!history.state?.started) {
                history.replaceState({started: true}, "");
                const routes = [...document.querySelectorAll("[data-switch^='/sign-in/']")].map(b => b.dataset.switch);
                for (const route of new Set(routes)) document.querySelector(`[data-switch="${route}"]`).click();
              }
            </script>"""), NOW)

        with h.env(), mock.patch.object(guts, "now", return_value=NOW), mock.patch.object(guts, "fetch_json", fake_fetch), \
                mock.patch.object(guts, "html_page", clicking):
            in_use = stored(h, ".claude"), stored(h, ".codex", "auth.json")
            handler = golemetry.make_handler(cards(), NOW)
            for service in ("Claude Team", "Codex Team"):
                self.assertEqual(post(handler, guts.refresh_path(service)), (204, ""))
            with quals.serving(handler) as url:
                dom = quals.chrome_dom(url, "--virtual-time-budget=3000")
            self.assertEqual((stored(h, ".claude"), stored(h, ".codex", "auth.json")), in_use)
            claude, codex = (log() for log in logs)
        self.assertEqual((len(claude), len(codex)), (1, 1))
        [[_, claude_args, claude_folder, _]], [[_, codex_args, codex_folder, _]] = claude, codex
        self.assertIn(guts.CLAUDE_LOGINS["Claude Team"].org, " ".join(claude_args))
        self.assertIn(guts.CODEX_LOGINS["Codex Team"].account, " ".join(codex_args))
        self.assertEqual((claude_folder, codex_folder),
                         (guts.CLAUDE_LOGINS["Claude Team"].config_dir, guts.CODEX_LOGINS["Codex Team"].home))
        rows = quals.OutputQuals.rows(dom)
        for label in ("Team Fable", "Team non-Fable", "Team Codex"):
            self.assertNotIn("is-error", rows[label])
            self.assertNotIn("sign-in", rows[label])

    def test_sign_in_that_fails_says_why(self):
        """Replicata: a login has run out. Click the button that signs in again. The sign-in fails.
        Expectata: until the click, the button's tooltip says what the button does. After the failure it has the reason, and the
        button can be clicked again.
        Resultata if red: the tooltip is that of another button, or nothing tells why the row is still gray."""
        card = dataclasses.replace(quals.OutputQuals.claude_card("Claude Team", 30, 10), error="ran out", sign_in="claude auth login")
        page = guts.html_page([card], at=NOW).replace("</script>", """
          const [button] = document.querySelectorAll("[data-switch^='/sign-in/']"), before = button.dataset.tip;
          window.fetch = async () => new Response("no such luck", {status: 500});
          button.click();
          const busy = button.disabled;
          setTimeout(() => document.body.dataset.seen = JSON.stringify(
            [before, busy, button.disabled, document.querySelector("[role=tooltip]").textContent]), 100);
        </script>""")
        _, dom = quals.browser_session(page, NOW, 1)
        self.assertIn("data-seen", dom)
        self.assertEqual(json.loads(html.unescape(re.search(r'<body [^>]*data-seen="([^"]*)"', dom)[1])),
                         [guts.L["sign_in"], True, False, "no such luck"])


if __name__ == "__main__":
    unittest.main()
