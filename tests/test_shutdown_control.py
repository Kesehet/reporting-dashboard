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
            "REPORTING_ENABLE_SHUTDOWN_API": "true",
            "REPORTING_SHUTDOWN_ADMIN_OIDS": "operator-oid",
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.ldap = patch.object(shutdown_control, "verify_token", return_value=None).start()
        self.sso = patch.object(shutdown_control, "verify_microsoft_token", return_value=None).start()
        self.addCleanup(patch.stopall)
        shutdown_control.install_shutdown_route(self.app, self.schedule)
        self.client = self.app.test_client()

    def test_disabled_route_does_not_exist(self):
        app = Flask(__name__)
        with patch.dict(os.environ, {"REPORTING_ENABLE_SHUTDOWN_API": "false"}):
            shutdown_control.install_shutdown_route(app, self.schedule)
        self.assertEqual(app.test_client().get("/internal/shutdown").status_code, 404)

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
