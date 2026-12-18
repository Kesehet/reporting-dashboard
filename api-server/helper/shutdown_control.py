"""Local Windows deployment control, separate from the public dashboard API."""
import _thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import socket
import threading

SHUTDOWN_PORT = 5011
logger = logging.getLogger(__name__)


def _schedule_stop():
    # Allow the small HTTP response to reach the client before interrupting
    # the server's main thread. Flask/Waitress use their normal exit paths.
    timer = threading.Timer(0.75, _thread.interrupt_main)
    timer.daemon = True
    timer.start()


class _ShutdownHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def log_message(self, *args):
        pass  # Record the shutdown event, not every local probe.

    def _empty(self, status):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if status != 204:
            self.send_header("Content-Length", "0")
        self.end_headers()
        self.wfile.flush()

    def do_GET(self):
        if self.path != "/internal/shutdown":
            return self._empty(404)
        # This private listener is never proxied by the public Flask app.
        # Accept only loopback Host and peers; reject forwarded/browser
        # cross-origin requests to reduce accidental shutdowns.
        expected_host = f"127.0.0.1:{self.server.server_port}"
        if (self.client_address[0] != "127.0.0.1"
                or self.headers.get("Host") != expected_host
                or any(name.lower() in ("origin", "referer", "forwarded",
                                        "via", "purpose", "sec-purpose")
                       or name.lower().startswith(("sec-fetch-", "x-forwarded-"))
                       for name in self.headers)):
            return self._empty(403)
        with self.server.request_lock:
            first_request = not self.server.shutdown_requested
            self.server.shutdown_requested = True
        try:
            self._empty(204)
        finally:
            if first_request:
                logger.warning("Local deployment shutdown requested")
                self.server.schedule_stop()

    def do_HEAD(self):
        self._empty(405)

    def do_POST(self):
        self._empty(405)

    def do_OPTIONS(self):
        self._empty(405)


class _LocalHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # Windows SO_REUSEADDR can permit a second listener on the same port.
        # Request exclusive ownership so a deployment cannot stop a different
        # process when a port is already occupied.
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def start_shutdown_listener(port=SHUTDOWN_PORT, schedule_stop=None):
    """Bind only to IPv4 loopback; no app login or token is required.

    Remote automation invokes this API on the host using Windows remoting.
    The public Flask/Waitress listener never exposes this route.
    """
    try:
        server = _LocalHTTPServer(("127.0.0.1", port), _ShutdownHandler)
    except OSError as error:
        logger.error("Local deployment listener unavailable on port %d (%s)", port, type(error).__name__)
        return None
    server.daemon_threads = True
    server.request_lock = threading.Lock()
    server.shutdown_requested = False
    server.schedule_stop = schedule_stop or _schedule_stop
    thread = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": 0.2},
                              name="deployment-control", daemon=True)
    thread.start()
    server.listener_thread = thread
    logger.info("Local deployment listener active on port %d", server.server_port)
    return server


def close_shutdown_listener(server):
    if server is not None:
        server.shutdown()
        server.server_close()
        server.listener_thread.join(timeout=3)
