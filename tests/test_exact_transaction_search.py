from pathlib import Path
import sys
import os
import tempfile
import requests
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from report_modules.search_txn import FluentAPIBase, FluentAPITransactionSearch, search_txn


class ExactTransactionSearchTests(unittest.TestCase):
    def test_exact_code_ignores_date_form_and_status(self):
        client = Mock()
        client.make_request.return_value = [{"id": 1, "trackingCode": "C-OLD"}]
        searcher = FluentAPITransactionSearch(client)
        with patch("report_modules.search_txn.get_list_of_days_between") as intervals:
            result = searcher.search_txn("C-OLD", "invalid", None, "unrelated-form", True, False)
        self.assertEqual(result, ["C-OLD"])
        intervals.assert_not_called()
        client.make_request.assert_called_once_with(
            "/txnquery/listValues", data={"withFormXml": "false", "setTrackingCode": "C-OLD", "setFetchLimit": "1"},
            retries=3, delay=2)

    def test_exact_details_allow_daily_cache(self):
        client = Mock()
        client.make_request.side_effect = [
            [{"id": 1, "trackingCode": "B-OLD", "formName": "Other Form", "formStatus": "Completed"}],
            {"propertyMap": {}}, {"submissionGroupNames": []},
        ]
        rows = FluentAPITransactionSearch(client).search_txn("B-OLD", None, None, "fnb-consumer", False, False)
        self.assertEqual(rows[0]["Form Name"], "Other Form")
        self.assertEqual(rows[0]["tracking_code"], "B-OLD")
        self.assertTrue(all(call.kwargs.get("use_cache", True) for call in client.make_request.call_args_list))

    def test_recent_browse_keeps_form_date_filters(self):
        client = Mock()
        client.make_request.return_value = []
        with patch("report_modules.search_txn.get_list_of_days_between", return_value=[
            {"start_date": "2026-11-01", "end_date": "2026-11-02"}
        ]):
            FluentAPITransactionSearch(client).search_txn("", "2026-11-01", "2026-11-02", "fnb-consumer", True, False)
        self.assertEqual(client.make_request.call_count, 3)
        for call in client.make_request.call_args_list:
            payload = call.kwargs["data"]
            self.assertEqual(payload["setFormCode"], "fnb-consumer")
            self.assertIn("setStartDate", payload)
            self.assertIn("setEndDate", payload)

    def test_multiple_codes_skip_empty_entries(self):
        with patch("report_modules.search_txn.FluentAPITransactionSearch") as factory:
            factory.return_value.search_txn.return_value = []
            search_txn({"tracking_codes": "C-ONE, , B-TWO,C-ONE,"}, None, None, False)
            self.assertEqual([call.args[0] for call in factory.return_value.search_txn.call_args_list], ["C-ONE", "B-TWO"])

    def test_daily_batch_preserves_columns_and_exposes_stable_ids(self):
        client = Mock()
        client.make_request.side_effect = [
            [{"id": 9007199254740993, "trackingCode": "SAME", "formName": "Form"}],
            [], [],
            {"propertyMap": {}}, {"submissionGroupNames": []},
        ]
        with patch("report_modules.search_txn.FluentAPITransactionSearch",
                   return_value=FluentAPITransactionSearch(client)):
            result = search_txn({"form_code": "fnb-consumer", "include_transaction_ids": "true"},
                                "2026-11-01", "2026-11-01", False)
        self.assertEqual(result["row_ids"], ["9007199254740993"])
        self.assertNotIn("_transaction_id", result["headers"])
        self.assertIn("tracking_code", result["headers"])
        self.assertEqual(result["rows"][0][result["headers"].index("tracking_code")], "SAME")
        for call in client.make_request.call_args_list[:3]:
            self.assertEqual(call.kwargs["data"]["setStartDate"], "2026-11-01T00:00:00 MDT")
            self.assertEqual(call.kwargs["data"]["setEndDate"], "2026-11-01T23:59:59 MDT")
            self.assertTrue(call.kwargs.get("use_cache", True))

    def test_daily_cache_reuses_success_and_does_not_cache_invalid_list_response(self):
        client = FluentAPIBase("https://example.test/fluentapi", username="test", password="test")
        client.session = Mock()
        bad = Mock(text='{"error":"unavailable"}')
        good = Mock(text='[{"id":1}]')
        client.session.post.side_effect = [bad, good]
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as directory, patch('cache_manager.CACHE_DIR', directory):
            try:
                os.chdir(directory)
                payload = {"setStartDate": "2026-11-01T00:00:00 MDT"}
                with patch("report_modules.search_txn.time.sleep") as sleep:
                    self.assertEqual(client.make_request("/txnquery/listValues", payload), [{"id": 1}])
                    sleep.assert_called_once_with(2)
                self.assertEqual(client.make_request("/txnquery/listValues", payload), [{"id": 1}])
                self.assertEqual(client.session.post.call_count, 2)
                self.assertEqual(len(list(Path(directory).glob("*.cache"))), 1)
                self.assertEqual(len(list(Path(directory).glob(".chart-cache-*"))), 0)
            finally:
                os.chdir(original)

    def test_invalid_lists_are_retried_but_never_cached_as_empty(self):
        client = FluentAPIBase("https://example.test/fluentapi", username="test", password="test")
        client.session = Mock()
        client.session.post.side_effect = [
            Mock(text='null'), Mock(text='[{"trackingCode":"C-INVALID"}]'), Mock(text='[]')
        ]
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as directory, patch('cache_manager.CACHE_DIR', directory):
            try:
                os.chdir(directory)
                with patch("report_modules.search_txn.time.sleep") as sleep:
                    self.assertEqual(client.make_request("/txnquery/listValues", {}), [])
                    self.assertEqual([call.args[0] for call in sleep.call_args_list], [2, 4])
                self.assertEqual(client.session.post.call_count, 3)
                self.assertEqual(client.make_request("/txnquery/listValues", {}), [])
                self.assertEqual(client.session.post.call_count, 3)
            finally:
                os.chdir(original)

    def test_exhausted_invalid_responses_are_not_cached(self):
        client = FluentAPIBase("https://example.test/fluentapi", username="test", password="test")
        client.session = Mock()
        client.session.post.return_value = Mock(text='{"error":"unavailable"}')
        original = os.getcwd()
        with tempfile.TemporaryDirectory() as directory, patch('cache_manager.CACHE_DIR', directory):
            try:
                os.chdir(directory)
                with patch("report_modules.search_txn.time.sleep"):
                    result = client.make_request("/txnquery/listValues", {})
                self.assertIn("error", result)
                self.assertEqual(client.session.post.call_count, 3)
                self.assertEqual(list(Path("jm_cache").glob("*.json")), [])
            finally:
                os.chdir(original)

    def test_permanent_auth_failure_is_not_retried(self):
        client = FluentAPIBase("https://example.test/fluentapi", username="test", password="test")
        client.session = Mock()
        response = requests.Response()
        response.status_code = 401
        client.session.post.return_value = response
        with patch("report_modules.search_txn.time.sleep") as sleep:
            result = client.make_request("/txnquery/listValues", {}, use_cache=False)
        self.assertEqual(result["http_status"], 401)
        self.assertEqual(client.session.post.call_count, 1)
        sleep.assert_not_called()


    def test_partial_day_keeps_transactions_when_one_list_and_detail_fail(self):
        client = Mock()
        client.make_request.side_effect = [
            [{"id": 1, "trackingCode": "C-ONE", "formStatus": "Saved"}],
            {"error": "JM HTTP 500"}, [],
            {"propertyMap": {}}, {"error": "detail unavailable"},
        ]
        with patch("report_modules.search_txn.FluentAPITransactionSearch",
                   return_value=FluentAPITransactionSearch(client)):
            response = search_txn({"include_transaction_ids": "true", "allow_partial": "true"},
                                  "2026-12-01", "2026-12-01", False)
        self.assertTrue(response["incomplete"])
        self.assertEqual(response["row_ids"], ["1"])
        self.assertEqual(response["rows"][0][response["headers"].index("tracking_code")], "C-ONE")
        self.assertEqual(client.make_request.call_args_list[-1].kwargs["retries"], 3)

    def test_failed_lists_are_not_reported_as_empty_success(self):
        client = Mock()
        client.make_request.side_effect = [{"error": "JM failed"}, [], []]
        with patch("report_modules.search_txn.FluentAPITransactionSearch",
                   return_value=FluentAPITransactionSearch(client)):
            result = search_txn({"include_transaction_ids": "true", "allow_partial": "true"},
                                "2026-12-01", "2026-12-01", False)
        self.assertTrue(result["incomplete"])
        self.assertEqual(result["rows"], [])

    def test_list_and_details_use_restart_cleared_cache_without_timeout(self):
        from cache_manager import clear_all_cache
        client = FluentAPIBase("https://example.test", username="test", password="test")
        client.session = Mock()
        client.session.post.side_effect = [
            Mock(text='[{"id":1}]'), Mock(text='{"propertyMap":{"isBankerAssisted":"true"}}'),
            Mock(text='[{"id":1}]'),
        ]
        client.session.get.return_value = Mock(text='{"submissionGroupNames":[]}')
        with tempfile.TemporaryDirectory() as directory, patch("cache_manager.CACHE_DIR", directory):
            for _ in range(2):
                self.assertEqual(client.make_request("/txnquery/listValues", {}), [{"id": 1}])
                self.assertEqual(client.make_request("/txnquery/firstValue", {"setId": "1"}),
                                 {"propertyMap": {"isBankerAssisted": "true"}})
                self.assertEqual(client.make_request("/transactions/v1/1", {}, method="GET"),
                                 {"submissionGroupNames": []})
            self.assertEqual(client.session.post.call_count, 2)
            self.assertEqual(client.session.get.call_count, 1)
            self.assertIsNone(client.session.post.call_args.kwargs["timeout"])
            self.assertIsNone(client.session.get.call_args.kwargs["timeout"])
            self.assertEqual(len(list(Path(directory).glob("*.cache"))), 3)
            clear_all_cache()
            client.make_request("/txnquery/listValues", {})
            self.assertEqual(client.session.post.call_count, 3)
