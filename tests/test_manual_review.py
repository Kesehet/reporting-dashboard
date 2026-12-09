from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
import tempfile
from flask import Flask, jsonify
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from report_modules.manual_review import archived_review_jobs, build_report, combine_review_jobs, job_rows, persist_live_reviews, cached_review_day, load_review_report, cached_live_review_jobs


class ManualReviewReportTests(unittest.TestCase):
    def test_review_outcome_and_completion_are_independent(self):
        task = {
            "submitKey": "review",
            "timeCompleted": "2026-11-21T12:00:00-05:00",
            "userLoginName": "reviewer",
            "comments": [{"message": "Reviewed"}, {"message": "Reviewed"}],
        }
        job = {
            "jobRefNumber": "C-A1",
            "status": "In Progress",
            "steps": [{
                "name": "Review Application",
                "status": "Completed",
                "result": "Approve",
                "jobActions": [{
                    "type": "Job Task Assign",
                    "submission": "review",
                    "timeActionExecuted": "2026-11-21T16:00:00Z",
                }],
            }],
            "txns": [task, {"comments": [{"message": "Unrelated note"}]}],
        }
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        row, = build_report([job, job], now)
        self.assertEqual(row["duration_seconds"], 3600)
        self.assertEqual(row["outcome"], "Approved")
        self.assertEqual(row["reviewer"], "reviewer")
        self.assertEqual(row["notes"], ["Reviewed"])
        self.assertFalse(row["completed"])
        completed, = build_report([{
            **job, "status": "Completed", "timeFinished": "2026-11-21T18:00:00Z",
        }], now)
        self.assertTrue(completed["completed"])

    def test_open_review_and_unreached_steps(self):
        job = {
            "jobRefNumber": "B-B1",
            "steps": [{
                "name": "Review Application",
                "status": "Pending",
            }],
        }
        now = datetime(2026, 11, 22, 18, tzinfo=timezone.utc)
        self.assertEqual(build_report([job], now), [])
        job["steps"][0].update(status="In Progress", timeCreated="2026-11-22T17:00:00Z")
        row, = build_report([job], now)
        self.assertEqual(row["application_type"], "Business")
        self.assertTrue(row["in_review"])
        self.assertFalse(row["completed"])
        self.assertEqual(row["duration_seconds"], 3600)
        self.assertIsNone(row["outcome"])

    def test_job_scan_loads_details_only_for_review_references(self):
        review = {"jobRefNumber": "C-A1", "steps": [{"name": "Review Application"}]}
        other = {"jobRefNumber": "C-A2", "steps": [{"name": "Application Start"}]}
        detail = {**review, "txns": [{"trackingCode": "C-A1"}]}
        workspace = Mock(base_url="https://workspace.example")
        workspace.session.post.side_effect = [
            SimpleNamespace(status_code=200, json=lambda: {"result": [other], "totalCount": 2}),
            SimpleNamespace(status_code=200, json=lambda: {"result": [review], "totalCount": 2}),
            SimpleNamespace(status_code=200, json=lambda: {"result": [detail], "totalCount": 1}),
        ]
        self.assertEqual(list(job_rows(workspace, "2026-11-21", "2026-11-23")), [detail])
        first, second, third = [
            call.kwargs["json"] for call in workspace.session.post.call_args_list
        ]
        self.assertEqual(first["attributes"], ["jobRefNumber", "steps"])
        self.assertEqual(second["fetchOffset"], 1)
        self.assertIn("txns.comments", third["attributes"])
        self.assertEqual(third["filters"][1]["criteria"], ["jobRefNumber IN ('C-A1')"])

    def test_workspace_channel_and_review_task_without_assignment_action(self):
        job = {
            "jobRefNumber": "C-B1",
            "status": "In Progress",
            "steps": [
                {"name": "Review Application", "status": "Completed",
                 "timeCreated": "2026-11-21T16:00:00Z",
                 "timeFinished": "2026-11-21T17:00:00Z"},
                {"name": "Approve Application", "status": "Completed"},
            ],
            "txns": [
                {"trackingCode": "C-B1", "properties": {"isBankerAssisted": True},
                 "comments": [{"message": "Unrelated"}]},
                {"trackingCode": "C-T1", "groupName": "Manual Review",
                 "formStatus": "Completed", "userLoginName": "reviewer",
                 "comments": [{"message": "Task note"}]},
            ],
            "comments": [
                {"trackingCode": "C-T1", "message": "Linked note"},
                {"trackingCode": "C-B1", "message": "Unrelated job note"},
            ],
        }
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        row, = build_report([job], now)
        self.assertEqual(row["channel"], "In-Branch")
        self.assertEqual(row["outcome"], "Approved")
        self.assertEqual(row["reviewer"], "reviewer")
        self.assertEqual(row["notes"], ["Task note", "Linked note"])
        self.assertFalse(row["completed"])
        job["txns"][0]["properties"]["isBankerAssisted"] = False
        online, = build_report([job], now)
        self.assertEqual(online["channel"], "Online")

    def test_structured_submissions_and_denial(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        job = {
            "jobRefNumber": "C-A1", "status": "Completed",
            "timeFinished": "2026-11-21T19:00:00Z",
            "steps": [{
                "name": "Manual Review", "status": "Completed", "result": "Denied",
                "timeCreated": "2026-11-21T16:00:00Z",
                "timeFinished": "2026-11-21T18:00:00Z",
                "jobActions": [{"submission": {"submitKey": "task"}}],
            }],
            "txns": [{"submitKey": "task", "formStatus": "Completed",
                      "timeCompleted": "2026-11-21T18:00:00Z",
                      "userLoginName": "reviewer", "comments": [{"message": "Denied"}],
                      "properties": {"isBankerAssisted": False}}],
        }
        row, = build_report([job], now)
        self.assertEqual(row["application_id"], "C-A1")
        self.assertEqual(row["application_type"], "Consumer")
        self.assertEqual(row["outcome"], "Denied")
        self.assertEqual(row["reviewer"], "reviewer")
        self.assertEqual(row["notes"], ["Denied"])
        self.assertEqual(row["channel"], "Online")
        self.assertEqual(row["duration_seconds"], 7200)
        self.assertTrue(row["completed"])

    def test_unreached_review_with_creation_timestamp_not_counted(self):
        now = datetime(2026, 11, 22, tzinfo=timezone.utc)
        job = {"jobRefNumber": "B-B2", "steps": [{
            "name": "Manual Review", "status": "Pending",
            "timeCreated": "2026-11-21T16:00:00Z",
        }]}
        self.assertEqual(build_report([job], now), [])

    def test_repeated_reviews_count_application_once(self):
        now = datetime(2026, 11, 22, 20, tzinfo=timezone.utc)
        job = {
            "jobRefNumber": "B-B2", "status": "In Progress",
            "steps": [
                {"name": "Manual Review", "status": "Completed",
                 "timeCreated": "2026-11-22T16:00:00Z",
                 "timeFinished": "2026-11-22T17:00:00Z", "result": "Approve"},
                {"name": "Manual Review", "status": "In Progress",
                 "timeCreated": "2026-11-22T18:00:00Z"},
            ],
        }
        row, = build_report([job, job], now)
        self.assertEqual(row["duration_seconds"], 10800)
        self.assertTrue(row["in_review"])
        self.assertFalse(row["completed"])

    def test_archive_uses_latest_snapshot_and_live_deduplication(self):
        import json
        job = {
            "jobRefNumber": "B-H1", "timeCreated": "2026-11-01T10:00:00Z",
            "steps": [{"name": "Manual Review", "status": "In Progress",
                       "timeCreated": "2026-11-01T11:00:00Z"}],
        }
        dump = json.dumps([{"_reportingTimelineArchive": [
            {"capturedAt": "2026-11-01T12:00:00Z", "job": job},
            {"capturedAt": "2026-11-01T13:00:00Z", "job": job},
            {"capturedAt": "2026-11-02T13:00:00Z",
             "job": {**job, "jobRefNumber": "B-H2", "timeCreated": "2026-10-01T10:00:00Z"}},
        ]}])
        connection = Mock()
        cursor = connection.cursor.return_value
        cursor.fetchmany.side_effect = [[(dump,)], []]
        archived = archived_review_jobs(connection, date(2026, 11, 1), date(2026, 11, 2))
        self.assertEqual(len(archived), 1)
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        row, = build_report(archived, now)
        self.assertEqual(row["duration_seconds"], 7200)
        self.assertTrue(row["archived"])
        live = {**job, "status": "Completed", "timeFinished": "2026-11-01T15:00:00Z",
                "steps": [{**job["steps"][0], "status": "Completed",
                           "timeFinished": "2026-11-01T14:00:00Z", "result": "Approve"}]}
        row, = build_report(combine_review_jobs(archived, [live]), now)
        self.assertTrue(row["completed"])
        self.assertFalse(row["archived"])
        cursor.close.assert_called_once()


    def test_live_results_are_saved_to_existing_workspace_archive(self):
        jobs = [{"jobRefNumber": "C-A1"}, {"jobRefNumber": "B-B1"}]
        with patch("DB.SQLConn") as sql_factory, patch("report_modules.workspace_archive.ensure_archive") as ensure, patch("report_modules.workspace_archive.save_snapshot") as save:
            sql = sql_factory.return_value
            self.assertTrue(persist_live_reviews(jobs))
            ensure.assert_called_once_with(sql.connection)
            self.assertEqual(save.call_count, 2)
            save.assert_any_call(sql.connection, "C-A1", jobs[0])
            save.assert_any_call(sql.connection, "B-B1", jobs[1])
            sql.disconnect.assert_called_once()
        with patch("DB.SQLConn") as sql_factory:
            self.assertTrue(persist_live_reviews([]))
            sql_factory.assert_not_called()

    def test_daily_merge_metadata_preserves_existing_report_fields(self):
        now = datetime(2026, 12, 1, tzinfo=timezone.utc)
        job = {"jobRefNumber": "C-A1", "steps": [{
            "name": "Manual Review", "status": "In Progress",
            "timeCreated": "2026-11-30T23:00:00Z"
        }]}
        row, = build_report([job], now)
        daily, = build_report([job], now, include_merge_metadata=True)
        self.assertEqual(daily.pop("_latest_review_started"), "2026-11-30T23:00:00+00:00")
        self.assertEqual(daily.pop("_review_notes"), [{"started": "2026-11-30T23:00:00+00:00", "notes": []}])
        self.assertEqual(row, daily)


    def test_daily_cache_reuses_success_and_separates_dates(self):
        from cache_manager import clear_all_cache
        app = Flask(__name__)
        day = date(2026, 12, 1)
        payload = {"rows": [{"application_id": "C-A1", "notes": ["note"],
                             "_latest_review_started": None, "_review_notes": []}],
                   "historical": False, "archive_saved": True}
        with tempfile.TemporaryDirectory() as directory, app.app_context(), \
                patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.load_review_report",
                      side_effect=lambda *_: jsonify(payload)) as load:
            first = cached_review_day(day, True).get_json()
            self.assertEqual(first, payload)
            legacy = cached_review_day(day, False).get_json()
            self.assertNotIn("_review_notes", legacy["rows"][0])
            self.assertEqual(legacy["rows"][0]["notes"], ["note"])
            self.assertEqual(load.call_count, 1)
            self.assertEqual(len(list(Path(directory).glob("*.cache"))), 1)
            cached_review_day(day + timedelta(days=1), True)
            self.assertEqual(load.call_count, 2)
            clear_all_cache()
            cached_review_day(day, True)
            self.assertEqual(load.call_count, 3)

    def test_daily_cache_keeps_complete_rows_and_generator_retries_archive(self):
        app = Flask(__name__)
        day = date(2026, 12, 1)
        with tempfile.TemporaryDirectory() as directory, app.app_context(), \
                patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.load_review_report") as load:
            load.side_effect = [
                (jsonify(error="failed"), 502),
                jsonify(rows=[], archive_saved=False),
                jsonify(rows=[], archive_saved=True),
            ]
            self.assertEqual(cached_review_day(day, True)[1], 502)
            self.assertEqual(list(Path(directory).glob("*.cache")), [])
            self.assertFalse(cached_review_day(day, True).get_json()["archive_saved"])
            self.assertFalse(cached_review_day(day, True).get_json()["archive_saved"])
            self.assertEqual(load.call_count, 2)
            self.assertTrue(cached_review_day(day, True, retry_archive=True).get_json()["archive_saved"])
            self.assertTrue(cached_review_day(day, True).get_json()["archive_saved"])
            self.assertEqual(load.call_count, 3)


    def test_live_rows_return_even_when_archive_and_channel_writes_fail(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date()
        job = {"jobRefNumber": "C-A1", "steps": [{
            "name": "Manual Review", "status": "In Progress",
            "timeCreated": day.isoformat() + "T00:00:00Z"
        }]}
        with app.app_context(), patch("DB.WorkspaceExtract"), \
                patch("report_modules.manual_review.load_archived_reviews", return_value=[]), \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=[job]), \
                patch("report_modules.manual_review.persist_live_reviews", return_value=False), \
                patch("report_modules.manual_review.channels_for", side_effect=RuntimeError("SQL unavailable")):
            result = load_review_report(day, day + timedelta(days=1), True).get_json()
        self.assertEqual(result["rows"][0]["application_id"], "C-A1")
        self.assertEqual(result["rows"][0]["channel"], "Unknown")
        self.assertFalse(result["archive_saved"])
        self.assertTrue(result["channel_lookup_failed"])
        self.assertNotIn("incomplete", result)


    def test_raw_workspace_jobs_reused_when_archive_write_needs_retry(self):
        from cache_manager import clear_all_cache
        day = date(2026, 12, 1)
        workspace = Mock(base_url="https://example.test/workspaces", username="test")
        jobs = [{"jobRefNumber": "C-A1"}]
        with tempfile.TemporaryDirectory() as directory, \
                patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.job_rows", return_value=jobs) as fetch:
            for _ in range(2):
                self.assertEqual(cached_live_review_jobs(workspace, day, day + timedelta(days=1)), jobs)
            fetch.assert_called_once()
            clear_all_cache()
            self.assertEqual(cached_live_review_jobs(workspace, day, day + timedelta(days=1)), jobs)
            self.assertEqual(fetch.call_count, 2)


    def test_local_generator_endpoint_requires_key_and_returns_status_only(self):
        from report_modules.manual_review import manual_review_api
        app = Flask(__name__)
        app.register_blueprint(manual_review_api)
        url = "/internal/cache/manual-review?start_date=2026-12-01&end_date=2026-12-01"
        with patch("report_modules.manual_review.request_identity", return_value={"role": "api_key"}), \
                patch("report_modules.manual_review.cached_review_day",
                      side_effect=lambda *args, **kwargs: jsonify(rows=[{"application_id": "C-A1"}], archive_saved=False)) as warm:
            client = app.test_client()
            self.assertEqual(client.post(url, environ_base={"REMOTE_ADDR": "192.0.2.1"}).status_code, 401)
            response = client.post(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {"warmed": True, "incomplete": False, "archive_saved": False})
            warm.assert_called_once_with(date(2026, 12, 1), True, retry_archive=True)
        with patch("report_modules.manual_review.request_identity", return_value=None):
            self.assertEqual(app.test_client().post(url).status_code, 401)


    def test_permission_denied_stops_repeated_writes_without_losing_live_rows(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date()
        jobs = [{"jobRefNumber": ref, "steps": [{
            "name": "Manual Review", "status": "In Progress",
            "timeCreated": day.isoformat() + "T00:00:00Z"
        }]} for ref in ("C-A1", "C-A2")]
        error = RuntimeError("42000", "The INSERT permission was denied. (229) (SQLExecDirectW)")
        with app.app_context(), patch("DB.WorkspaceExtract"), patch("DB.SQLConn") as sql, \
                patch("report_modules.workspace_archive.ensure_archive"), \
                patch("report_modules.workspace_archive.save_snapshot", side_effect=error) as save, \
                patch("report_modules.manual_review.load_archived_reviews", return_value=[]), \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=jobs), \
                patch("report_modules.manual_review.channels_for", return_value={}):
            result = load_review_report(day, day + timedelta(days=1), True).get_json()
            self.assertEqual({row["application_id"] for row in result["rows"]}, {"C-A1", "C-A2"})
            self.assertFalse(result["archive_saved"])
            self.assertNotIn("incomplete", result)
            save.assert_called_once()
            sql.return_value.disconnect.assert_called_once()

    def test_unexpected_archive_exception_does_not_fail_live_report(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date()
        job = {"jobRefNumber": "C-A1", "steps": [{
            "name": "Manual Review", "status": "In Progress",
            "timeCreated": day.isoformat() + "T00:00:00Z"
        }]}
        with app.app_context(), patch("DB.WorkspaceExtract"), \
                patch("report_modules.manual_review.load_archived_reviews", return_value=[]), \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=[job]), \
                patch("report_modules.manual_review.persist_live_reviews", side_effect=RuntimeError("archive unavailable")), \
                patch("report_modules.manual_review.channels_for", return_value={}):
            response = load_review_report(day, day + timedelta(days=1), True)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["rows"][0]["application_id"], "C-A1")
            self.assertFalse(response.get_json()["archive_saved"])


    def test_retry_reuses_scan_and_successful_detail_batches(self):
        from report_modules.manual_review import WorkspaceReportError
        day = date(2026, 12, 1)
        jobs = [{"jobRefNumber": f"C-A{i}", "steps": [{"name": "Manual Review"}]}
                for i in range(12)]
        workspace = Mock(base_url="https://workspace.example", username="test")
        with tempfile.TemporaryDirectory() as directory, patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.query_jobs",
                      side_effect=[iter(jobs), iter(jobs[:10]), WorkspaceReportError("HTTP 500"),
                                   iter(jobs[10:])]) as query:
            with self.assertRaises(WorkspaceReportError):
                list(job_rows(workspace, day, day + timedelta(days=1), cache_stages=True))
            self.assertEqual(list(job_rows(workspace, day, day + timedelta(days=1), cache_stages=True)), jobs)
            self.assertEqual(query.call_count, 4)
            self.assertEqual(list(job_rows(workspace, day, day + timedelta(days=1), cache_stages=True)), jobs)
            self.assertEqual(query.call_count, 4)
            self.assertEqual(workspace.login.call_count, 2)

    def test_complete_report_with_unknown_channel_is_reusable(self):
        app = Flask(__name__)
        day = date(2026, 12, 1)
        payload = {"rows": [{"application_id": "C-A1", "notes": [], "channel": "Unknown"}],
                   "archive_saved": False, "channel_lookup_failed": True}
        with tempfile.TemporaryDirectory() as directory, app.app_context(), \
                patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.load_review_report",
                      side_effect=lambda *_: jsonify(payload)) as load:
            self.assertEqual(cached_review_day(day, True).get_json(), payload)
            self.assertEqual(cached_review_day(day, True).get_json(), payload)
            load.assert_called_once()
            cached_review_day(day, True, retry_archive=True)
            self.assertEqual(load.call_count, 2)

    def test_incomplete_history_is_not_cached_as_complete(self):
        app = Flask(__name__)
        day = date(2026, 12, 1)
        with tempfile.TemporaryDirectory() as directory, app.app_context(), \
                patch("cache_manager.CACHE_DIR", directory), \
                patch("report_modules.manual_review.load_review_report",
                      side_effect=lambda *_: jsonify(rows=[], incomplete=True, archive_saved=True)) as load:
            for _ in range(2):
                self.assertTrue(cached_review_day(day, True).get_json()["incomplete"])
            self.assertEqual(load.call_count, 2)
            self.assertEqual(list(Path(directory).glob("*.cache")), [])


    def test_older_dates_check_both_sources_and_deduplicate_live_jobs(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date() - timedelta(days=90)
        def job(ref):
            return {"jobRefNumber": ref, "timeCreated": day.isoformat() + "T00:00:00Z",
                    "steps": [{"name": "Manual Review", "status": "Completed",
                               "timeCreated": day.isoformat() + "T01:00:00Z"}]}
        archived = [{**job(ref), "_manualReviewCapturedAt": day.isoformat() + "T12:00:00Z"}
                    for ref in ("C-OLD", "C-BOTH")]
        live = [job(ref) for ref in ("C-LIVE", "C-BOTH")]
        with app.app_context(), patch("DB.WorkspaceExtract") as workspace, \
                patch("report_modules.manual_review.load_archived_reviews", return_value=archived) as archive, \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=live) as fetch, \
                patch("report_modules.manual_review.persist_live_reviews", return_value=False) as save, \
                patch("report_modules.manual_review.channels_for", return_value={}):
            payload = load_review_report(day, day + timedelta(days=1), True).get_json()
        self.assertEqual(payload["created_from"], day.isoformat())
        self.assertEqual(payload["created_through"], day.isoformat())
        self.assertEqual(payload["history_coverage"], "both")
        self.assertEqual(payload["archive_job_count"], 2)
        self.assertEqual(payload["workspace_job_count"], 2)
        self.assertNotIn("incomplete", payload)
        rows = {row["application_id"]: row for row in payload["rows"]}
        self.assertEqual(set(rows), {"C-OLD", "C-LIVE", "C-BOTH"})
        self.assertTrue(rows["C-OLD"]["archived"])
        self.assertFalse(rows["C-BOTH"]["archived"])
        archive.assert_called_once_with(day, day + timedelta(days=1))
        fetch.assert_called_once_with(workspace.return_value, day, day + timedelta(days=1))
        save.assert_called_once_with(live)

    def test_empty_archive_does_not_skip_older_workspace_dates(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date() - timedelta(days=180)
        with app.app_context(), patch("DB.WorkspaceExtract"), \
                patch("report_modules.manual_review.load_archived_reviews", return_value=[]) as archive, \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=[]) as fetch:
            payload = load_review_report(day, day + timedelta(days=1), True).get_json()
        self.assertEqual(payload["rows"], [])
        self.assertEqual(payload["history_coverage"], "both")
        self.assertNotIn("incomplete", payload)
        archive.assert_called_once()
        fetch.assert_called_once()

    def test_workspace_failure_retains_available_archived_rows(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date() - timedelta(days=90)
        job = {"jobRefNumber": "C-OLD", "timeCreated": day.isoformat() + "T00:00:00Z",
               "_manualReviewCapturedAt": day.isoformat() + "T12:00:00Z",
               "steps": [{"name": "Manual Review", "status": "Completed",
                          "timeCreated": day.isoformat() + "T01:00:00Z"}]}
        with app.app_context(), patch("DB.WorkspaceExtract"), \
                patch("report_modules.manual_review.load_archived_reviews", return_value=[job]), \
                patch("report_modules.manual_review.cached_live_review_jobs", side_effect=RuntimeError("unavailable")), \
                patch("report_modules.manual_review.channels_for", return_value={}):
            payload = load_review_report(day, day + timedelta(days=1), True).get_json()
        self.assertEqual(payload["rows"][0]["application_id"], "C-OLD")
        self.assertTrue(payload["incomplete"])
        self.assertEqual(payload["history_coverage"], "archive_only")

    def test_archive_read_failure_retains_live_results(self):
        app = Flask(__name__)
        day = datetime.now(timezone.utc).date() - timedelta(days=90)
        job = {"jobRefNumber": "C-LIVE", "steps": [{"name": "Manual Review",
                "status": "In Progress", "timeCreated": day.isoformat() + "T01:00:00Z"}]}
        with app.app_context(), patch("DB.WorkspaceExtract"), \
                patch("report_modules.manual_review.load_archived_reviews", side_effect=RuntimeError("SQL unavailable")), \
                patch("report_modules.manual_review.cached_live_review_jobs", return_value=[job]), \
                patch("report_modules.manual_review.persist_live_reviews", return_value=False), \
                patch("report_modules.manual_review.channels_for", return_value={}):
            payload = load_review_report(day, day + timedelta(days=1), True).get_json()
        self.assertEqual(payload["rows"][0]["application_id"], "C-LIVE")
        self.assertEqual(payload["history_coverage"], "live_only")
        self.assertTrue(payload["incomplete"])

    def test_legacy_route_accepts_ranges_longer_than_31_days(self):
        from report_modules.manual_review import manual_review_api
        app = Flask(__name__)
        app.register_blueprint(manual_review_api)
        with patch("report_modules.manual_review.verify_microsoft_token", return_value={"sub": "test"}), \
                patch("report_modules.manual_review.load_review_report",
                      side_effect=lambda *_: jsonify(rows=[])) as load:
            response = app.test_client().get(
                "/reports/manual-review?start_date=2026-01-01&end_date=2026-12-08",
                headers={"X-MSAL-ID-Token": "test"})
        self.assertEqual(response.status_code, 200)
        load.assert_called_once_with(date(2026, 1, 1), date(2026, 12, 9), False)
