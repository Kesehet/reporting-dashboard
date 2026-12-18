from datetime import date
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qsl, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
import cache_gen


class DefaultReportCacheTests(unittest.TestCase):
    def test_defaults_include_today_and_six_previous_days(self):
        review, txns = cache_gen.default_report_requests(date(2026, 12, 3))
        self.assertEqual(len(review), 7)
        self.assertEqual(len(txns), 7)
        for requests, method in ((review, "POST"), (txns, "GET")):
            self.assertTrue(all(verb == method for verb, _ in requests))
            params = [dict(parse_qsl(urlsplit(path).query)) for _, path in requests]
            self.assertEqual([p["start_date"] for p in params],
                             ["2026-12-03", "2026-12-02", "2026-12-01", "2026-11-30",
                              "2026-11-29", "2026-11-28", "2026-11-27"])
            self.assertTrue(all(p["start_date"] == p["end_date"] for p in params))
        self.assertEqual(parse_qsl(urlsplit(txns[0][1]).query), [
            ("start_date", "2026-12-03"), ("end_date", "2026-12-03"),
            ("form_code", "fnb-consumer"), ("include_transaction_ids", "true"),
            ("allow_partial", "true"), ("showComma", "false"), ("eCATrackingCode", "%"),
        ])

    def test_incomplete_reports_are_not_counted_as_cached(self):
        response = Mock(status_code=200, headers={"Content-Type": "application/json"})
        response.json.return_value = {"rows": [], "incomplete": True}
        with patch("cache_gen.requests.request", return_value=response) as request:
            with self.assertRaises(ValueError):
                cache_gen.warm_request("GET", "/charts/Transaction%20Logger?x=1", {})
            self.assertIsNone(request.call_args.kwargs["timeout"])
            response.json.return_value = {"warmed": True, "archive_saved": False}
            self.assertEqual(cache_gen.warm_request("POST", "/internal/cache/manual-review?x=1", {}),
                             "report cached; SQL archive not saved")

    def test_generator_prioritizes_default_reports_and_skips_old_report_replays(self):
        from unittest.mock import mock_open
        logs = "/charts/Other?start_date=__OFFSET_-1__\n/charts/Transaction Logger?old=1\n"
        with patch.dict("os.environ", {"ALL_FILTERS_CHART_API_KEY": "test"}), \
                patch("cache_gen.load_runtime_environment"), patch("cache_gen.update_metrics"), \
                patch("builtins.open", mock_open(read_data=logs)), \
                patch("cache_gen.warm_request", return_value="cached") as warm:
            self.assertEqual(cache_gen.generate_cache(), 0)
        paths = [call.args[1] for call in warm.call_args_list]
        self.assertEqual(len(paths), 15)
        self.assertTrue(all(p.startswith("/internal/cache/manual-review?") for p in paths[:7]))
        self.assertTrue(all(p.startswith("/charts/Transaction%20Logger?") for p in paths[7:14]))
        self.assertTrue(paths[-1].startswith("/charts/Other?"))


    def test_default_warmup_submits_shared_job_and_polls_to_completion(self):
        ident = "a" * 32
        queued = Mock(status_code=200)
        queued.json.return_value = {"status": "queued", "id": ident}
        completed = Mock(status_code=200)
        completed.json.return_value = {"status": "complete", "archive_saved": False}
        path = "/internal/cache/manual-review?start_date=2026-12-09&end_date=2026-12-09"
        headers = {"X-API-KEY": "test", "X-Usage-Source": "cache-generator"}
        with patch("cache_gen.requests.request", side_effect=[queued, completed]) as request, \
                patch("cache_gen.time.sleep") as sleep:
            self.assertEqual(cache_gen.warm_request("POST", path, headers),
                             "report cached; SQL archive not saved")
        self.assertEqual(request.call_args_list[0].args,
                         ("POST", cache_gen.BASE_URL + "/reports/jobs/manual-review"))
        self.assertEqual(request.call_args_list[0].kwargs["json"]["day"], "2026-12-09")
        self.assertEqual(request.call_args_list[1].args,
                         ("GET", cache_gen.BASE_URL + "/reports/jobs/manual-review/" + ident))
        sleep.assert_called_once_with(2)
