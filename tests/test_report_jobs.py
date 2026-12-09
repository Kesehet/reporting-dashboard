from pathlib import Path
import sys
import time
import unittest
from threading import Event
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from report_modules.report_jobs import ReportJobs


class SharedReportJobTests(unittest.TestCase):
    def wait_for_result(self, manager, ident):
        end = time.monotonic() + 3
        while time.monotonic() < end:
            job = manager.get("transactions", ident)
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(.01)
        self.fail("Test worker did not finish")

    def test_concurrent_clients_share_work_and_disconnect_does_not_cancel(self):
        manager = ReportJobs(workers=1)
        release = Event()
        entered = Event()
        def load():
            entered.set()
            release.wait(3)
            return {"rows": [[1]]}
        loader = Mock(side_effect=load)
        self.addCleanup(manager.pool.shutdown)
        self.addCleanup(release.set)
        first = manager.start("transactions", ("transactions", "2026-12-09"), loader)
        self.assertTrue(entered.wait(2))
        second = manager.start("transactions", ("transactions", "2026-12-09"), loader)
        self.assertEqual(first["id"], second["id"])
        self.assertIsNone(manager.get("manual-review", first["id"]))
        release.set()
        result = self.wait_for_result(manager, first["id"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["result"], {"rows": [[1]]})
        loader.assert_called_once()

    def test_incomplete_day_preserves_data_and_retry_gets_new_job(self):
        manager = ReportJobs(workers=1)
        self.addCleanup(manager.pool.shutdown)
        key = ("transactions", "2026-12-09")
        first = manager.start("transactions", key, lambda: {"rows": [[1]], "incomplete": True})
        job = self.wait_for_result(manager, first["id"])
        self.assertEqual(job["status"], "incomplete")
        self.assertEqual(job["result"]["rows"], [[1]])
        retry = manager.start("transactions", key, lambda: {"rows": [[1], [2]]})
        self.assertNotEqual(first["id"], retry["id"])
        self.assertEqual(self.wait_for_result(manager, retry["id"])["status"], "complete")

    def test_failed_jobs_are_retryable_and_errors_are_not_returned(self):
        manager = ReportJobs(workers=1)
        self.addCleanup(manager.pool.shutdown)
        loader = Mock(side_effect=RuntimeError("private payload"))
        key = ("transactions", "2026-12-09")
        job = manager.start("transactions", key, loader)
        result = self.wait_for_result(manager, job["id"])
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("result", result)
        retry = manager.start("transactions", key, lambda: {"rows": []})
        self.assertEqual(self.wait_for_result(manager, retry["id"])["status"], "complete")


class ReportJobRouteTests(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        from report_modules.report_job_api import report_job_api
        app = Flask(__name__)
        app.register_blueprint(report_job_api)
        self.client = app.test_client()
        self.url = "/reports/jobs/manual-review"
        self.body = {"day": "2026-12-09"}

    def test_reader_receives_cached_rows_without_queuing(self):
        with patch("report_modules.report_job_api.verify_microsoft_token", return_value={"sub": "user"}), \
                patch("report_modules.report_job_api.cached_day", return_value={"rows": [{"application_id": "C-A"}]}), \
                patch("report_modules.report_job_api.report_jobs.start") as start:
            response = self.client.post(self.url, json=self.body, headers={"X-MSAL-ID-Token": "test"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["result"]["rows"], [{"application_id": "C-A"}])
            start.assert_not_called()

    def test_generator_is_local_and_receives_no_rows(self):
        with patch("report_modules.report_job_api.request_identity", return_value={"role": "api_key"}), \
                patch("report_modules.report_job_api.cached_day", return_value={"rows": [{"application_id": "C-A"}], "archive_saved": True}):
            headers = {"X-API-KEY": "test"}
            denied = self.client.post(self.url, json=self.body, headers=headers,
                                      environ_base={"REMOTE_ADDR": "192.0.2.1"})
            self.assertEqual(denied.status_code, 401)
            response = self.client.post(self.url, json=self.body, headers=headers)
            self.assertEqual(response.get_json(), {"status": "complete", "archive_saved": True})

    def test_poll_requires_authorization_and_never_confuses_report_kind(self):
        ident = "a" * 32
        with patch("report_modules.report_job_api.verify_token", return_value=None), \
                patch("report_modules.report_job_api.report_jobs.get") as lookup:
            self.assertEqual(self.client.get(self.url + "/" + ident).status_code, 401)
            lookup.assert_not_called()
        with patch("report_modules.report_job_api.verify_microsoft_token", return_value={"sub": "user"}), \
                patch("report_modules.report_job_api.report_jobs.get", return_value=None) as lookup:
            response = self.client.get(self.url + "/" + ident, headers={"X-MSAL-ID-Token": "test"})
            self.assertEqual(response.status_code, 404)
            lookup.assert_called_once_with("manual-review", ident)
