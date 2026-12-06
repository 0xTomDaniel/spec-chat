#!/usr/bin/env python3
"""QA fixture login front (qa.toml services.front; mockups #prototype-unreachable): a front before a review service that
asks each browser to log in once at each address, as a box's own front may. Every request at an address, the service's
own and each lane's prototype origin alike, whose browser holds no login cookie for that host is answered with its login
page; Log in sets that host's cookie and returns to the address asked. With it, the request goes on to the review
service, its host kept, so the service names each lane's prototype origin at the front's port. Spec Chat knows nothing
of it: it names no front and holds no login.

usage: front.py <review service address> <port>
"""

import html
import http.client
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

COOKIE = "front-login=yes"
LOGIN = "/__front/login"
# The cookie goes with a framed page's requests too, at an origin other than its page's: SameSite=None, which needs
# Secure, which a browser takes on loopback addresses (localhost and its subdomains, 127.0.0.1) over plain HTTP.
SET_COOKIE = COOKIE + "; Path=/; HttpOnly; SameSite=None; Secure"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
       "upgrade"}
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Log in</title></head>
<body><h1>Log in</h1><p>This front asks each browser to log in once at <code>%s</code>.</p>
<form method="post" action="%s"><button type="submit">Log in</button></form></body></html>
"""


class Handler(BaseHTTPRequestHandler):
    def logged_in(self):
        return any(part.strip() == COOKIE for line in self.headers.get_all("Cookie", []) for part in line.split(";"))

    def login_page(self):
        host = self.headers.get("Host", "")
        body = (PAGE % (html.escape(host), html.escape(LOGIN + "?next=" + quote(self.path, safe="")))).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_in(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        target = parse_qs(urlsplit(self.path).query).get("next", ["/"])[0]
        self.send_response(303)
        self.send_header("Set-Cookie", SET_COOKIE)
        self.send_header("Location", target if target.startswith("/") and not target.startswith("//") else "/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def forward(self):
        at = urlsplit(self.server.upstream)
        connection = http.client.HTTPConnection(at.netloc, timeout=120)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        headers = {name: value for name, value in self.headers.items() if name.lower() not in HOP}
        try:
            connection.request(self.command, self.path, body=body, headers=headers)
            answer = connection.getresponse()
            self.send_response(answer.status)
            for name, value in answer.getheaders():
                if name.lower() not in HOP:
                    self.send_header(name, value)
            self.end_headers()
            while self.command != "HEAD":
                chunk = answer.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            connection.close()

    def handle_one(self):
        if urlsplit(self.path).path == LOGIN and self.command == "POST":
            return self.log_in()
        return self.forward() if self.logged_in() else self.login_page()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = handle_one

    def log_message(self, *args):
        pass


def main():
    upstream, port = sys.argv[1], int(sys.argv[2])
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.upstream = upstream
    server.serve_forever()


if __name__ == "__main__":
    main()
