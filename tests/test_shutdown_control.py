import http.client
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from helper import shutdown_control


class ShutdownControlTests(unittest.TestCase):
    def setUp(self):
        self.schedule = Mock()
        self.server = shutdown_control.start_shutdown_listener(port=0, schedule_stop=self.schedule)
        self.assertIsNotNone(self.server)
        self.addCleanup(shutdown_control.close_shutdown_listener, self.server)
        self.port = self.server.server_port

    def call(self, method="GET", path="/internal/shutdown", headers=None):
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            client.request(method, path, headers=headers or {})
            response = client.getresponse()
            return response.status, response.read(), response.getheader("Cache-Control")
        finally:
            client.close()

    def test_listener_is_loopback_only(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_get_requires_no_dashboard_auth_and_schedules_once(self):
        for _ in range(2):
            self.assertEqual(self.call(), (204, b"", "no-store"))
        self.schedule.assert_called_once_with()

    def test_wrong_method_or_path_never_stops_server(self):
        for method in ("HEAD", "POST", "OPTIONS"):
            self.assertEqual(self.call(method=method)[0], 405)
        for path in ("/health", "/internal/shutdown?x=1"):
            self.assertEqual(self.call(path=path)[0], 404)
        self.schedule.assert_not_called()

    def test_forwarded_and_external_hosts_rejected(self):
        for headers in ({"Host": "external.invalid"}, {"X-Forwarded-For": "192.0.2.1"},
                        {"Forwarded": "for=192.0.2.1"}, {"Via": "proxy"}):
            self.assertEqual(self.call(headers=headers)[0], 403)
        self.schedule.assert_not_called()

    def test_browser_origin_requests_rejected(self):
        for headers in ({"Origin": "https://external.invalid"}, {"Referer": "https://external.invalid"},
                        {"Sec-Fetch-Site": "cross-site"}, {"Purpose": "prefetch"}):
            self.assertEqual(self.call(headers=headers)[0], 403)
        self.schedule.assert_not_called()


if __name__ == "__main__":
    unittest.main()
