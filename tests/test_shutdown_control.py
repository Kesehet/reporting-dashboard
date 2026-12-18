import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from flask import Flask

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api-server"))
from helper import shutdown_control


class ShutdownControlTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.schedule = Mock()
        self.environment = patch.dict(os.environ, {
            "REPORTING_SHUTDOWN_ADMIN_OIDS": "operator-oid",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.ldap = patch.object(shutdown_control, "verify_token", return_value=None).start()
        self.sso = patch.object(shutdown_control, "verify_microsoft_token", return_value=None).start()
        self.addCleanup(patch.stopall)
        shutdown_control.install_shutdown_route(self.app, self.schedule)
        self.client = self.app.test_client()

    def test_route_is_available_without_enable_flag(self):
        self.ldap.return_value = {"role": "grp_SSO_DIS_ITBSReportAdmin"}
        for old_value in (None, "false"):
            with self.subTest(old_enable_flag=old_value), patch.dict(os.environ):
                if old_value is None:
                    os.environ.pop("REPORTING_ENABLE_SHUTDOWN_API", None)
                else:
                    os.environ["REPORTING_ENABLE_SHUTDOWN_API"] = old_value
                app = Flask(__name__)
                schedule = Mock()
                shutdown_control.install_shutdown_route(app, schedule)
                response = app.test_client().get("/internal/shutdown", headers={"Authorization": "Bearer verified"})
                self.assertEqual(response.status_code, 204)
                self.assertEqual(response.data, b"")
                schedule.assert_called_once_with()

    def test_no_login_or_shared_chart_key_cannot_stop_server(self):
        for headers in ({}, {"X-API-KEY": "existing-chart-key"},
                        {"X-MSAL-ID-Token": "unverified-placeholder"},
                        {"Authorization": "Bearer invalid"}):
            self.assertEqual(self.client.get("/internal/shutdown", headers=headers).status_code, 403)
        self.schedule.assert_not_called()

    def test_verified_non_admin_is_forbidden(self):
        self.ldap.return_value = {"role": "grp_SSO_DIS_ITBSReportUser"}
        self.assertEqual(self.client.get("/internal/shutdown", headers={"Authorization": "Bearer verified"}).status_code, 403)
        self.schedule.assert_not_called()

    def test_head_post_and_query_string_cannot_trigger_shutdown(self):
        self.ldap.return_value = {"role": "grp_SSO_DIS_ITBSReportAdmin"}
        headers = {"Authorization": "Bearer verified"}
        self.assertEqual(self.client.head("/internal/shutdown", headers=headers).status_code, 405)
        self.assertEqual(self.client.post("/internal/shutdown", headers=headers).status_code, 405)
        self.assertEqual(self.client.get("/internal/shutdown?token=unsafe", headers=headers).status_code, 400)
        self.schedule.assert_not_called()

    def test_valid_admin_get_returns_empty_204_and_schedules_once(self):
        self.ldap.return_value = {"role": "grp_SSO_DIS_ITBSReportAdmin"}
        headers = {"Authorization": "Bearer verified"}
        for _ in range(2):
            result = self.client.get("/internal/shutdown", headers=headers)
            self.assertEqual(result.status_code, 204)
            self.assertEqual(result.data, b"")
            self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.schedule.assert_called_once_with()

    def test_verified_sso_oid_requires_explicit_allowlist(self):
        headers = {"X-MSAL-ID-Token": "verified"}
        self.sso.return_value = {"oid": "someone-else"}
        self.assertEqual(self.client.get("/internal/shutdown", headers=headers).status_code, 403)
        self.sso.return_value = {"oid": "operator-oid"}
        self.assertEqual(self.client.get("/internal/shutdown", headers=headers).status_code, 204)
        self.schedule.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
