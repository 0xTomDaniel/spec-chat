#!/usr/bin/env python3
"""QA fixture HTTPS front that forwards a range of ports (review-service #prototype-front; mockups #acceptance-live-loop):
as a box's front that forwards ports and answers no host name but the box's, it listens with TLS at <host> on each port
given and carries each connection, decrypted, to the same port on loopback, both ways until either end closes, an
upgrade to a WebSocket included; it reads no request and asks the service nothing. Its certificate, made at start by
openssl into <dir>, names <host> alone. It is not front.py, the login front, which reads each request to ask for a
login: this one passes bytes, as a port-forwarding front does.

usage: port-front.py <host> <dir> <port>...
"""

import ipaddress
import os
import select
import socket
import ssl
import subprocess
import sys
import threading


def certificate(host, folder):
    """A self-signed certificate and its key for `host` alone, in `folder`."""
    cert, key = os.path.join(folder, "front.crt"), os.path.join(folder, "front.key")
    try:
        ipaddress.ip_address(host)
        name = "IP:" + host
    except ValueError:
        name = "DNS:" + host
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert, "-days",
                    "2", "-subj", "/CN=" + host, "-addext", "subjectAltName=" + name], check=True, capture_output=True)
    return cert, key


def carry(one, other):
    """What each socket receives, to the other, until either end closes."""
    peer = {one: other, other: one}
    try:
        while True:
            # TLS may hold decrypted bytes the socket no longer signals
            ready = [sock for sock in peer if getattr(sock, "pending", lambda: 0)()] or select.select(list(peer), [], [])[0]
            for sock in ready:
                data = sock.recv(65536)
                if not data:
                    return
                peer[sock].sendall(data)
    except OSError:
        return
    finally:
        for sock in peer:
            try:
                sock.close()
            except OSError:
                pass


def forward(context, connection, port):
    try:
        browser = context.wrap_socket(connection, server_side=True)
        box = socket.create_connection(("127.0.0.1", port))
    except OSError:
        connection.close()
        return
    carry(browser, box)


def listen(context, host, port):
    server = socket.create_server((host, port))
    while True:
        connection, _ = server.accept()
        threading.Thread(target=forward, args=(context, connection, port), daemon=True).start()


def main(argv):
    host, folder, *ports = argv
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*certificate(host, folder))
    threads = [threading.Thread(target=listen, args=(context, host, int(port)), daemon=True) for port in ports]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


if __name__ == "__main__":
    main(sys.argv[1:])
