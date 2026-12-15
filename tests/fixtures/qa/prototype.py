#!/usr/bin/env python3
"""QA fixture prototype (qa.toml services.prototype; mockups #prototype): a tiny product on loopback, the running
prototype a prototype mockup frames. It serves the weekly report screen built from the repo's fixture data
(base/fixtures/weekly-totals.json) at two routes: reports/weekly, the teams' totals as cards, a team's last three weeks
opening on a press with the product's own motion, or at load for the team its address names (?team=), and an export
dialog; and reports/weekly-table, another direction of that screen (mockups #directions), every team's last three weeks
in one table. It saves a weekly goal a form POSTs to reports/weekly/goal, value=<n>, in its fixture data while it runs,
answering with the goal it saved; answers a message on its WebSocket live/echo; and streams reports/parts, its answer in
three parts over time. Run live, given its code, a file a lane's checkout holds, its weekly report shows that code's
first line and a field saving the goal, and reloads itself as its code changes, over its own WebSocket live/reload
(mockups #prototype-updated, #acceptance-live-write); run live with --no-reload, it keeps no connection open to its
server, so it shows a change to its code only when loaded again (mockups #prototype-reload-done). Product code: it carries nothing of Spec Chat's, and serves each route only at its root, the cards page
loading its script and style there by absolute paths, with helmet's default Content-Security-Policy and
X-Frame-Options, as an Express product ships; the review service serves it at the lane's prototype origin
(review-service #prototype-proxy).

usage: prototype.py <port> [<code> [--no-reload]]
"""

import base64
import hashlib
import html
import json
import select
import struct
import sys
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs

DATA = Path(__file__).resolve().parent / "base" / "fixtures" / "weekly-totals.json"
ROUTE = "/reports/weekly"
TABLE_ROUTE = "/reports/weekly-table"
GOAL_ROUTE = "/reports/weekly/goal"
PARTS_ROUTE, PARTS, PART_SECONDS = "/reports/parts", ("Payments 1,284\n", "Search 962\n", "Mobile 731\n"), 0.6
CODE = Path(sys.argv[2]) if len(sys.argv) > 2 else None  # run live: the product's code, as a lane's checkout holds it
RELOADS = sys.argv[3:] != ["--no-reload"]  # run live, it reloads itself over its own WebSocket as its code changes
SAVED = {}  # the fixture data it saves while it runs: the weekly goal
WEBSOCKET_GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
# helmet's defaults, which each route's page is served with
POLICY = ("default-src 'self';base-uri 'self';font-src 'self' https: data:;form-action 'self';frame-ancestors 'self';"
          "img-src 'self' data:;object-src 'none';script-src 'self';script-src-attr 'none';"
          "style-src 'self' https: 'unsafe-inline';upgrade-insecure-requests")
STYLE_PATH, SCRIPT_PATH = "/assets/report.css", "/assets/report.js"
STYLE = """
:root{--ui-page:#ffffff;--ui-surface:#ffffff;--ui-surface-soft:#f5f5f5;--ui-ink:#333333;--ui-muted:#525252;
--ui-border:#dfdfdf;--ui-action:#1d4ed8;--ui-focus:#1d4ed8;--ui-font:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
--ui-space-1:4px;--ui-space-2:8px;--ui-space-3:12px;--ui-space-4:16px;--ui-space-5:24px;--ui-radius:8px;--ui-motion-duration:150ms;
--ui-motion-ease:ease-out}
*{box-sizing:border-box}
body{margin:0;background:var(--ui-page);color:var(--ui-ink);font:16px/1.5 var(--ui-font)}
.app-bar{display:flex;justify-content:space-between;align-items:center;padding:var(--ui-space-4) var(--ui-space-5);
border-bottom:1px solid var(--ui-border);font-weight:600}
.app-bar .week{color:var(--ui-muted);font-weight:500}
main{display:flex;gap:var(--ui-space-5);align-items:flex-start;padding:var(--ui-space-5)}
.cards{display:flex;flex-direction:column;gap:var(--ui-space-3);flex:0 0 320px}
.team-card{display:flex;justify-content:space-between;width:100%;padding:var(--ui-space-4);border:1px solid var(--ui-border);
border-radius:var(--ui-radius);background:var(--ui-surface);color:inherit;font:inherit;cursor:pointer;
transition:background var(--ui-motion-duration) var(--ui-motion-ease)}
.team-card:hover,.team-card[aria-pressed=true]{background:var(--ui-surface-soft)}
.team-card:focus-visible,button:focus-visible{outline:2px solid var(--ui-focus);outline-offset:2px}
.total{font-weight:600}
.team-panel{flex:1 1 auto;padding:var(--ui-space-5);border:1px solid var(--ui-border);border-radius:var(--ui-radius);
opacity:0;transition:opacity var(--ui-motion-duration) var(--ui-motion-ease)}
.team-panel.open{opacity:1}
.team-panel h2{margin:0 0 var(--ui-space-3);font-size:20px}
.weeks{list-style:none;margin:0 0 var(--ui-space-4);padding:0}
.weeks li{display:flex;justify-content:space-between;padding:var(--ui-space-2) 0;border-bottom:1px solid var(--ui-border)}
.export{padding:var(--ui-space-2) var(--ui-space-4);border:0;border-radius:var(--ui-radius);background:var(--ui-action);
color:var(--ui-page);font:inherit;font-weight:600;cursor:pointer}
.export:disabled{opacity:.5;cursor:not-allowed}
.dialog{margin-top:var(--ui-space-4);padding:var(--ui-space-4);border:1px solid var(--ui-border);border-radius:var(--ui-radius)}
[hidden]{display:none!important}
.teams{width:100%;max-width:760px;border-collapse:collapse;font:inherit;font-variant-numeric:tabular-nums}
.teams th,.teams td{padding:var(--ui-space-3) var(--ui-space-4);border-bottom:1px solid var(--ui-border);text-align:right}
.teams th:first-child,.teams td:first-child{text-align:left}
.teams th{color:var(--ui-muted);font-weight:500}
.teams .now{font-weight:600}
.live{display:flex;flex-wrap:wrap;gap:var(--ui-space-3);align-items:center;padding:0 var(--ui-space-5) var(--ui-space-5);color:var(--ui-muted)}
.live input{width:8em;padding:var(--ui-space-1) var(--ui-space-2);border:1px solid var(--ui-border);border-radius:var(--ui-radius);font:inherit}
.live button{padding:var(--ui-space-1) var(--ui-space-3);border:1px solid var(--ui-border);border-radius:var(--ui-radius);
background:var(--ui-surface);color:var(--ui-ink);font:inherit;cursor:pointer}
.live output{color:var(--ui-ink);font-weight:600}
@media (max-width:640px){main{flex-direction:column}.cards{flex:none;width:100%}.team-panel{width:100%}
.teams{font-size:13px}.teams th,.teams td{padding:var(--ui-space-2) var(--ui-space-1)}}
@media (prefers-reduced-motion:reduce){.team-card,.team-panel{transition:none}}
"""
SCRIPT = """
const data = JSON.parse(document.getElementById('totals').textContent);
const panel = document.getElementById('team-panel'), dialog = document.getElementById('export-dialog');
const cards = [...document.querySelectorAll('.team-card')];
function openTeam(card) {
  const team = data.teams.find(t => t.team === card.dataset.team);
  document.querySelectorAll('.team-card').forEach(c => c.setAttribute('aria-pressed', String(c === card)));
  panel.querySelector('h2').textContent = team.team;
  panel.querySelector('.weeks').replaceChildren(...data.weeks.map((week, i) => {
    const row = document.createElement('li');
    row.innerHTML = '<span></span><span></span>';
    row.firstChild.textContent = week;
    row.lastChild.textContent = team.totals[i].toLocaleString('en-US');
    return row;
  }));
  dialog.hidden = true;
  panel.hidden = false;
  requestAnimationFrame(() => requestAnimationFrame(() => panel.classList.add('open')));
}
for (const card of cards) card.addEventListener('click', () => openTeam(card));
const named = cards.find(card => card.dataset.team === new URLSearchParams(location.search).get('team'));
if (named) openTeam(named);
document.getElementById('export').addEventListener('click', () => {
  dialog.querySelector('code').textContent = panel.querySelector('h2').textContent.toLowerCase() + '-' + data.weeks.at(-1) + '.csv';
  dialog.hidden = false;
});
const goal = document.getElementById('goal');
if (goal) { // run live: the goal saves without leaving the page, and the page reloads as its code changes
  goal.addEventListener('submit', async event => {
    event.preventDefault();
    const answer = await fetch(goal.action, { method: 'POST', body: new URLSearchParams(new FormData(goal)) });
    document.getElementById('goal-saved').textContent = (await answer.text()).trim();
  });
  const version = document.getElementById('code').dataset.version;
  if (version) {
    const live = new WebSocket(location.origin.replace(/^http/, 'ws') + '/live/reload?v=' + version);
    live.addEventListener('message', () => location.reload());
  }
}
"""


def code():
    """The product's code as it runs live: its first line and a version of the whole, or None when not live."""
    if CODE is None:
        return None
    try:
        text = CODE.read_text(encoding="utf-8")
    except OSError:
        text = ""
    return (text.splitlines() or [""])[0], hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def live_footer():
    """Run live, the weekly report's goal field and the code it runs."""
    running = code()
    if running is None:
        return ""
    saved = "Goal saved: %s" % SAVED["goal"] if "goal" in SAVED else ""
    return ('<footer class="live"><form id="goal" method="post" action="%s"><label for="goal-value">Weekly goal</label> '
            '<input id="goal-value" name="value" inputmode="numeric"> <button type="submit" id="goal-save">Save goal</button> '
            '<output id="goal-saved">%s</output></form><span id="code"%s>%s</span></footer>'
            % (GOAL_ROUTE, html.escape(saved), ' data-version="%s"' % running[1] if RELOADS else "", html.escape(running[0])))


def page(route):
    """The weekly report at `route`: its team cards, or its team table."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    week = data["weeks"][-1]
    if route == TABLE_ROUTE:
        head = "".join('<th scope="col">%s</th>' % html.escape(w) for w in data["weeks"])
        rows = "".join("<tr><td>%s</td>%s</tr>" % (html.escape(team["team"]), "".join(
            '<td%s>%s</td>' % (' class="now"' if i == len(team["totals"]) - 1 else "", "{:,}".format(total))
            for i, total in enumerate(team["totals"]))) for team in data["teams"])
        main = '<main><table class="teams"><thead><tr><th scope="col">Team</th>%s</tr></thead><tbody>%s</tbody></table></main>' % (head, rows)
        return ("""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Weekly report</title><style>%s</style></head>
<body><header class="app-bar"><span>Weekly report</span><span class="week">%s</span></header>
%s</body></html>
""" % (STYLE, html.escape(week), main)).encode("utf-8")
    cards = "".join(
        '<button type="button" class="team-card" data-team="%s"><span class="team">%s</span><span class="total">%s</span></button>'
        % (html.escape(team["team"]), html.escape(team["team"]), "{:,}".format(team["totals"][-1])) for team in data["teams"])
    return ("""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Weekly report</title><link rel="stylesheet" href="%s"></head>
<body><header class="app-bar"><span>Weekly report</span><span class="week">%s</span></header>
<main><section class="cards" aria-label="Teams">%s</section>
<section class="team-panel" id="team-panel" hidden><h2></h2><ol class="weeks"></ol>
<button type="button" class="export" id="export">Export CSV</button>
<div class="dialog" id="export-dialog" role="dialog" aria-label="Export" hidden><p><code></code> downloads.</p></div></section></main>
%s<script type="application/json" id="totals">%s</script><script src="%s"></script></body></html>
""" % (STYLE_PATH, html.escape(week), cards, live_footer(), json.dumps(data).replace("</", "<\\/"), SCRIPT_PATH)).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/live/echo", "/live/reload") and self.headers.get("Sec-WebSocket-Key"):
            return self.socket(path)
        if path == PARTS_ROUTE:
            return self.parts()
        if path == "/":
            return self.answer(200, b"prototype\n", "text/plain; charset=utf-8")
        if path in (ROUTE, TABLE_ROUTE):
            return self.answer(200, page(path), "text/html; charset=utf-8",
                               [("Content-Security-Policy", POLICY), ("X-Frame-Options", "SAMEORIGIN")])
        if path == STYLE_PATH:
            return self.answer(200, STYLE.encode("utf-8"), "text/css; charset=utf-8")
        if path == SCRIPT_PATH:
            return self.answer(200, SCRIPT.encode("utf-8"), "text/javascript; charset=utf-8")
        return self.answer(404, b"not found\n", "text/plain; charset=utf-8")

    do_HEAD = do_GET

    def do_POST(self):
        """The goal a form saves, value=<n>: kept in its fixture data, answered by naming it."""
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
        if self.path.split("?", 1)[0] != GOAL_ROUTE:
            return self.answer(404, b"not found\n", "text/plain; charset=utf-8")
        value = parse_qs(body).get("value", [""])[0].strip()
        if not value:
            return self.answer(400, b"No goal given\n", "text/plain; charset=utf-8")
        SAVED["goal"] = value
        self.answer(200, ("Goal saved: %s\n" % value).encode("utf-8"), "text/plain; charset=utf-8")

    def parts(self):
        """reports/parts: three lines sent over time, each as it is ready, the answer ending after the last."""
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()  # no length: the answer ends as the connection closes
        for at, part in enumerate(PARTS):
            if at:
                time.sleep(PART_SECONDS)
            self.wfile.write(part.encode("utf-8"))
            self.wfile.flush()

    def socket(self, path):
        """A WebSocket (RFC 6455): live/echo answers each message with it, echo: before it; live/reload sends reload
        once the product's code is no longer the version the page loaded (?v=), as it changes. Either ends as the page
        closes it."""
        accept = base64.b64encode(hashlib.sha1(self.headers["Sec-WebSocket-Key"].encode() + WEBSOCKET_GUID).digest())
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                         b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        self.close_connection = True
        loaded = parse_qs(self.path.partition("?")[2]).get("v", [""])[0]
        while True:
            if path == "/live/reload" and code() is not None and code()[1] != loaded:
                return self.frame(1, b"reload")
            if not select.select([self.connection], [], [], 0.2)[0]:
                continue
            opcode, data = self.read_frame()
            if opcode is None or opcode == 8:
                return self.frame(8, b"")
            if opcode == 1 and path == "/live/echo":
                self.frame(1, b"echo: " + data)

    def read_frame(self):
        """One frame a page sent, unmasked: its opcode and data; None at the connection's end. Read from the socket
        itself: a page sends nothing before the upgrade's answer, so nothing waits in the request's buffer."""
        def exact(size):
            got = b""
            while len(got) < size:
                part = self.connection.recv(size - len(got))
                if not part:
                    raise EOFError
                got += part
            return got
        try:
            head = exact(2)
            size = head[1] & 127
            if size >= 126:
                size = struct.unpack(">H" if size == 126 else ">Q", exact(2 if size == 126 else 8))[0]
            mask = exact(4) if head[1] & 128 else b"\0\0\0\0"
            data = exact(size)
        except (EOFError, OSError):
            return None, b""
        return head[0] & 15, bytes(byte ^ mask[i % 4] for i, byte in enumerate(data))

    def frame(self, opcode, data):
        """One frame to the page, unless it is gone."""
        size = len(data)
        head = bytes([128 | opcode, size]) if size < 126 else bytes([128 | opcode, 126]) + struct.pack(">H", size)
        try:
            self.wfile.write(head + data)
        except OSError:
            pass

    def answer(self, status, body, kind, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


if __name__ == "__main__":
    from listen import Server  # run as a script; qa-fixture-review-state.py loads this file for its pages

    Server(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
