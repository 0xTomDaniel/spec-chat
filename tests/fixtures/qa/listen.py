"""The QA fixture's HTTP server: http.server's ThreadingHTTPServer bound with no name lookup.

HTTPServer.server_bind names the server by socket.getfqdn, a reverse DNS lookup that blocked 35 s on a macOS runner;
review-serve.py's ReviewThreadingHTTPServer binds the same way."""
import socketserver
from http.server import ThreadingHTTPServer


class Server(ThreadingHTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]
