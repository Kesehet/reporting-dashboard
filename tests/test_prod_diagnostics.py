"""Production report/diagnostic regressions with no live database access."""
import ast
import logging
import os
from unittest.mock import Mock, patch
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from report_modules import documentCenterReports as doc
from report_modules.shotclockapplicationsReports import shot_clock_application_insights
import runtime_logging


class DocumentCenterTests(unittest.TestCase):
    def setUp(self):
        self.sql = Mock(connection=object())
        self.txn = Mock()
        self.conn = patch.object(doc, "SQLConn", return_value=self.sql).start()
        patch.object(doc, "Transaction", return_value=self.txn).start()
        self.addCleanup(patch.stopall)

    def test_line_only_fetches_documents_and_users_on_one_connection(self):
        self.txn.get_transactions_by_sql_query.return_value = [{"noofdocs": 7, "numofusers": 4}]
        result = doc.get_document_center_monthly_insights_line("2026-01-01", "2026-02-28")
        self.assertEqual(result["list"][0]["data"], [7, 7])
        self.assertEqual(result["list"][1]["data"], [4, 4])
        self.assertEqual(self.txn.get_transactions_by_sql_query.call_count, 2)
        self.conn.assert_called_once_with(kind="CustomerDocumentCenter")
        self.sql.connect.assert_called_once()
        self.sql.disconnect.assert_called_once()

    def test_table_preserves_categories_and_qualifies_date_column(self):
        self.txn.get_transactions_by_sql_query.side_effect = [
            [{"noofdocs": 7, "numofusers": 4}], 1, 2, 3,
        ]
        result = doc.get_document_center_monthly_insights("2026-01-01", "2026-01-31")
        self.assertEqual([row[1] for row in result["rows"]], [4, 7, 1, 2, 3])
        for call in self.txn.get_transactions_by_sql_query.call_args_list:
            self.assertIn("dc.CreatedDate >=", call.args[0])

    def test_failed_document_center_connection_does_not_retry_or_return_zero(self):
        self.sql.connection = None
        with self.assertRaises(ConnectionError):
            doc.get_document_center_monthly_insights_line("2026-01-01", "2026-01-31")
        self.sql.connect.assert_called_once()
        self.sql.disconnect.assert_called_once()
        self.txn.get_transactions_by_sql_query.assert_not_called()

    def test_shot_clock_disconnects_when_query_raises(self):
        self.txn.get_transactions_by_sql_query.side_effect = RuntimeError("database failure")
        with self.assertRaises(RuntimeError):
            shot_clock_application_insights("2026-01-01", "2026-01-31", {})
        self.sql.disconnect.assert_called_once()


class CsvCompletionTests(unittest.TestCase):
    def test_failed_postprocessing_does_not_mark_file_loaded(self):
        # Exercise the actual scheduling function with its I/O boundaries mocked.
        loader = Path(__file__).resolve().parents[1] / "api-server" / "csvLoader.py"
        tree = ast.parse(loader.read_text(encoding="utf-8"))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "get_csv")
        connection = Mock()
        mark_loaded = Mock()
        preflight = Mock()
        from datetime import datetime
        ns = {
            "SQLConn": Mock(return_value=connection), "Transaction": Mock(),
            "os": os, "logging": logging, "datetime": datetime,
            "get_env_value": lambda key: "true", "update_metrics": Mock(),
            "file_exists_in_conf": lambda *args: False,
            "prepare_rows": lambda path: [{"eCA Tracking Code": "B-fixture", "Primary Name": "Joe"}],
            "deduplicate_tracking_codes": lambda rows: rows,
            "_ensure_csv_write_key": preflight, "core_process": Mock(return_value="ok"),
            "post_process_txns": Mock(side_effect=RuntimeError("postprocessing failed")),
            "update_conf": mark_loaded, "log_file": Mock(), "update_JMExtracts": Mock(),
        }
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(loader), "exec"), ns)
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "example.csv").touch()
            with self.assertRaises(RuntimeError):
                ns["get_csv"](folder_path=directory, run_jm=False)
            preflight.assert_called_once()
            mark_loaded.assert_not_called()
            connection.disconnect.assert_called_once()
            ns["post_process_txns"].side_effect = None
            ns["get_csv"](folder_path=directory, run_jm=False)
            mark_loaded.assert_called_once_with("example.csv", directory)


class RuntimeLoggingTests(unittest.TestCase):
    def test_log_files_are_rotated_and_bounded(self):
        root = logging.getLogger()
        previous_level = root.level
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(runtime_logging, "MAX_LOG_BYTES", 1000):
                handler = runtime_logging.configure_logging("test-prod", directory)
                try:
                    for i in range(100):
                        record = logging.LogRecord("test", logging.INFO, "", 1, "summary %d " + "x" * 70, (i,), None)
                        handler.handle(record)
                    files = list(Path(directory).glob("test-prod.log*"))
                    self.assertEqual(len(files), 3)
                    self.assertTrue(all(file.stat().st_size <= 1000 for file in files))
                finally:
                    root.removeHandler(handler)
                    root.setLevel(previous_level)
                    handler.close()


if __name__ == "__main__":
    unittest.main()
