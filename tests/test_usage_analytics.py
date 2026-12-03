import sys
import base64
import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from flask import Flask, g
from usage_analytics import DAY, UsageStore, install_usage_analytics, replay_url


class UsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "new" / "usage-analytics.sqlite3"
        self.store = UsageStore(self.path)

    def test_window_ranking_restart_and_privacy(self):
        now = time.time()
        chart = "Monthly In Branch Report"
        url = replay_url(chart, {"start_date": "2026-11-01", "end_date": "2026-11-24"})
        self.assertTrue(url)
        self.assertIsNone(replay_url(chart, {"start_date": "2026-11-01",
            "end_date": "2026-11-24", "api_key": "secret"}))
        for source, at in [("dashboard", now-1), ("dashboard", now-2),
                           ("dashboard", now-DAY-1), ("cache-generator", now-3)]:
            self.store.record("chart", chart, "GET", 200, 42, source, "hit", url, at)
        other = UsageStore(self.path)
        self.assertEqual(other.summary(now)["chart"][0]["count"], 3)
        self.assertEqual(other.ranked_cache_urls(now)[0]["count"], 2)
        self.assertEqual(other.ranked_cache_urls(now)[0]["url"], url)

    def test_retention_and_chart_method_aggregation(self):
        now = time.time()
        self.store.record("chart", "Monthly In Branch Report", "GET", now=now-31*DAY)
        self.store.record("chart", "Monthly In Branch Report", "GET", now=now)
        self.store.record("chart", "Monthly In Branch Report", "POST", now=now)
        self.assertEqual(self.store.summary(now)["chart"][0]["count"], 2)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 2)

    def test_retention_boundary_and_legacy_migration(self):
        self.path.parent.mkdir(parents=True)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TABLE usage_events (
                id INTEGER PRIMARY KEY, at REAL NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL,
                method TEXT NOT NULL, status INTEGER NOT NULL, duration_ms REAL NOT NULL,
                source TEXT NOT NULL, cache_state TEXT NOT NULL, replay_url TEXT)""")
            now = time.time()
            for at in (now-30*DAY, now-30*DAY-1, now-7*DAY):
                db.execute("INSERT INTO usage_events VALUES (NULL,?,?,?,?,?,?,?,?,?)",
                           (at, "api", "/legacy", "GET", 200, 0, "dashboard", "", None))
        self.store.record("api", "/new", now=now, actor="person@example.test", actor_status="reported")
        data = self.store.summary(now)
        self.assertEqual(sum(row["count"] for row in data["api"]), 3)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM usage_events").fetchone()[0], 3)
        self.assertTrue(any(row["actor"] is None and row["actor_status"] == "unknown" for row in data["requester_activity"]))
        self.assertTrue(any(row["actor"] == "person@example.test" for row in data["requester_activity"]))

    def test_requester_attribution(self):
        app = Flask(__name__)
        app.config["USAGE_ANALYTICS_DB"] = self.path
        install_usage_analytics(app)

        @app.get("/charts/<name>")
        def chart(name):
            g.usage_identity = "msal"
            return {"ok": True}

        @app.get("/other")
        def other():
            return {"ok": True}

        client = app.test_client()
        payload = base64.urlsafe_b64encode(json.dumps({"preferred_username": "person@example.test"}).encode()).decode().rstrip("=")
        token = "header." + payload + ".signature"
        client.get("/charts/Monthly%20In%20Branch%20Report", headers={"X-MSAL-ID-Token": token})
        client.get("/other", headers={"X-MSAL-ID-Token": "invalid"})
        with patch("usage_analytics.request_identity", return_value={"role": "api_key"}):
            client.get("/other", headers={"X-API-KEY": "secret"})
            client.get("/other", headers={"X-API-KEY": "secret", "X-Usage-Source": "cache-generator"})
        with patch("usage_analytics.verify_token", return_value={"preferred_username": "person@example.test"}):
            client.post("/usage-report/tab", json={"tab": "Monthly Report"})
        report = self.store.summary()
        rows = report["requester_activity"]
        self.assertEqual({row["kind"] for row in rows if row["actor_status"] == "reported"}, {"api", "chart"})
        self.assertTrue(any(row["actor"] == "person@example.test" and row["actor_status"] == "verified" for row in rows))
        self.assertTrue(any(row["source"] == "api-client" and row["actor"] is None for row in rows))
        self.assertTrue(any(row["actor_status"] == "unknown" for row in rows))
        self.assertEqual(report["cache_warm_requests"], 1)
        self.assertNotIn("secret", str(report))
        self.assertNotIn(token, str(report))

    def test_http_routes_and_fail_open(self):
        app = Flask(__name__)
        app.config["USAGE_ANALYTICS_DB"] = self.path
        install_usage_analytics(app)

        @app.get("/charts/<name>")
        def chart(name):
            g.usage_identity = "session"
            g.usage_cache = "miss"
            return {"ok": True}

        client = app.test_client()
        url = "/charts/Monthly%20In%20Branch%20Report?start_date=2026-11-01&end_date=2026-11-24"
        self.assertEqual(client.get(url).status_code, 200)
        self.assertEqual(client.get("/usage-report").status_code, 401)
        with patch("usage_analytics.verify_token", return_value={"role": "session"}):
            self.assertEqual(client.post("/usage-report/tab", json={"tab": "Monthly Report"}).status_code, 204)
            data = client.get("/usage-report").get_json()
            self.assertEqual(data["chart"][0]["cache_misses"], 1)
            self.assertEqual(data["api"][0]["name"], "/charts/<name>")
            self.assertEqual(data["tab"][0]["count"], 1)
            self.assertEqual(client.post("/usage-report/tab", json={"tab": "private customer"}).status_code, 400)
        with patch("usage_analytics.UsageStore.record", side_effect=OSError):
            self.assertEqual(client.get(url).status_code, 200)


if __name__ == "__main__":
    unittest.main()
