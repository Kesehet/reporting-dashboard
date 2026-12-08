from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from report_modules.manual_review_reconcile import reconciliation
from report_modules.workspace_archive import sql_error_diagnostic


def review_job(code, task_code=None, *, active=False, archived=False):
    status = "In Progress" if active else "Completed"
    job = {
        "jobRefNumber": code, "status": "In Progress",
        "steps": [{"name": "Manual Review", "status": status,
                   "timeCreated": "2026-12-01T10:00:00Z"}],
        "txns": [],
    }
    if task_code:
        job["steps"][0]["jobActions"] = [{"submission": task_code}]
        job["txns"] = [{"trackingCode": task_code, "formStatus": status}]
    if archived:
        job["_manualReviewCapturedAt"] = "2026-12-02T00:00:00Z"
    return job


class ReconciliationTests(unittest.TestCase):
    def test_distinguishes_application_count_from_live_completed_tasks(self):
        jobs = [review_job(f"C-A{i}", f"C-T{i}") for i in range(46)]
        jobs += [review_job("C-PENDING", "C-PENDING-T", active=True),
                 review_job("C-OLD", "C-OLD-T", archived=True)]
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        result = reconciliation(jobs, now, [f"C-T{i}" for i in range(46)])
        self.assertEqual(result["report_applications"], 48)
        self.assertEqual(result["live_linked_completed_task_count"], 46)
        self.assertEqual(result["applications_without_live_completed_task"], ["C-OLD", "C-PENDING"])
        self.assertEqual(result["workspace_comparison"]["workspace_only_task_ids"], [])
        self.assertEqual(result["workspace_comparison"]["report_only_live_completed_task_ids"], [])

    def test_reports_unmatched_workspace_ids(self):
        now = datetime(2026, 12, 8, tzinfo=timezone.utc)
        result = reconciliation([review_job("C-A", "C-T")], now, ["C-OTHER"])
        self.assertEqual(result["workspace_comparison"]["workspace_only_task_ids"], ["C-OTHER"])
        self.assertEqual(result["workspace_comparison"]["report_only_live_completed_task_ids"], ["C-T"])

    def test_sql_diagnostics_omit_raw_customer_values(self):
        error = Exception("42000", "[SQL Server]Invalid column name 'private_value'. (207) (SQLExecDirectW)")
        output = sql_error_diagnostic(error)
        self.assertIn("SQLSTATE=42000", output)
        self.assertIn("native=207", output)
        self.assertIn("category=invalid column", output)
        self.assertNotIn("private_value", output)
