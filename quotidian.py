#!/usr/bin/env python3
"""Usage dashboard for Claude, OpenAI Codex, Antigravity, GitHub Copilot and Claude Duet.

    python3 quotidian.py   # open http://127.0.0.1:8765/, serve the page's buttons and fetch what its settings name
    python3 -W error quals.py    # run the quals

Standard library only, Python 3.11+. Zero command-line parameters. The browser keeps the settings.
Reads logins that each service's own CLI made; embeds no secrets. Each service gets one source and no
fallback. A failure shows as an error row for that service.
"""
import dataclasses
import datetime as dt
import http.server
import os
import runpy
import sys
import threading
import traceback
import webbrowser

import quotidiguts as guts

DEFAULT_PORT = guts.DEFAULT_PORT


@dataclasses.dataclass
class Snapshot:
    """Keep the readings and write lock alive across changes to the request handler."""
    cards: dict[str, guts.Card]
    fetched: dict[str, dt.datetime]  # when the server last read each service
    lock: threading.Lock = dataclasses.field(default_factory=threading.Lock)
    handler: type = dataclasses.field(init=False)


def make_handler(cards=(), fetched_at=None, *, app=guts):
    assert fetched_at is not None or not cards, "readings need their fetch time"
    snapshot = Snapshot({c.service: c for c in cards}, {c.service: fetched_at for c in cards})
    assert len(snapshot.cards) == len(cards), "one reading per service"
    snapshot.handler = app.request_handler(snapshot)
    checked = app.REVISION

    def reload_source():
        nonlocal checked
        with snapshot.lock:
            stamp = app.revision()
            if stamp == checked:
                return
            try:
                # Read the source directly, even for same-size edits within one second.
                saved = runpy.run_path(app.SOURCE)
                fresh = saved["request_handler"](snapshot)
                fresh.publish(snapshot.cards, snapshot.fetched)
                snapshot.handler = fresh
            except Exception:
                traceback.print_exc()
            checked = stamp

    def dispatch(request, address, server):
        reload_source()
        snapshot.handler(request, address, server)

    def packet():
        """What sharing.py uploads: the latest readings, as the saved code and settings show them."""
        reload_source()
        with snapshot.sweep:
            snapshot.handler.update("/poll", ())
        with snapshot.lock:
            return snapshot.handler.packet(snapshot.cards.values())

    dispatch.packet = packet
    dispatch.settled = snapshot.settled
    return dispatch


def make_server():
    """Holds the port. Requests wait until `main` gives it a handler and starts to serve."""
    return http.server.ThreadingHTTPServer(("127.0.0.1", DEFAULT_PORT), None)


def main(argv):
    assert not argv, guts.L["no_cli_args"]
    url = guts.DASHBOARD_URL
    # Before the page is written, so that a second start fails without touching the first one's.
    srv = make_server()
    try:
        # A page without rows. The browser that opens it has the settings.
        srv.RequestHandlerClass = make_handler(*guts.write_dashboard([]))
        settings = os.path.join(guts.data_dir(), "publish.json")
        if os.path.isfile(settings):
            import sharing
            sharing.start(srv.RequestHandlerClass, **guts.read_json(settings))
        print(url, flush=True)
        webbrowser.open(url)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
