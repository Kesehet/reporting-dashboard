"""Opt-in HTTP shutdown for the process hosting serve.py.

This management endpoint is intentionally not a dashboard navigation item.
It never accepts chart API keys, unsigned SSO headers or URL credentials.
"""
import _thread
import threading

from flask import Response, request
from authentication import verify_microsoft_token, verify_token
from config import get_env_value

_ADMIN_ROLE = "grp_SSO_DIS_ITBSReportAdmin"


def _authorized_admin():
    msal = request.headers.get("X-MSAL-ID-Token", "").strip()
    authorization = request.headers.get("Authorization", "").strip()
    if msal:
        identity = verify_microsoft_token(msal)
    elif authorization:
        identity = verify_token(authorization)
    else:
        return False
    if not isinstance(identity, dict):
        return False

    # LDAP role is signed by the server; Azure roles are signed by the
    # configured tenant and audience. Do not trust request_identity's loose
    # SSO presence check or the chart API key for administrative actions.
    if identity.get("role") == _ADMIN_ROLE:
        return True
    roles = identity.get("roles")
    if isinstance(roles, list) and _ADMIN_ROLE in roles:
        return True
    # Optional explicitly configured Azure object IDs for SSO administrators.
    # Check them only against a verified Microsoft token (not caller headers).
    if msal and isinstance(identity.get("oid"), str):
        allowed = {
            item.strip().lower()
            for item in (get_env_value("REPORTING_SHUTDOWN_ADMIN_OIDS") or "").split(",")
            if item.strip()
        }
        return identity["oid"].lower() in allowed
    return False


def _schedule_stop():
    # Give the empty 204 response time to reach the client, then interrupt
    # the main Python thread. Waitress and Flask handle KeyboardInterrupt
    # using their usual process-exit path rather than calling os._exit.
    timer = threading.Timer(0.75, _thread.interrupt_main)
    timer.daemon = True
    timer.start()


def install_shutdown_route(app, schedule_stop=None):
    if (get_env_value("REPORTING_ENABLE_SHUTDOWN_API") or "").lower() not in ("1", "true", "yes"):
        return
    schedule = schedule_stop or _schedule_stop
    lock = threading.Lock()
    requested = False

    def empty(status):
        return Response(status=status, headers={"Cache-Control": "no-store"})

    @app.get("/internal/shutdown")
    def shutdown():
        nonlocal requested
        # Flask automatically maps HEAD to GET; a probe must never stop us.
        if request.method != "GET":
            return empty(405)
        if request.args:
            return empty(400)
        if not _authorized_admin():
            return empty(403)
        with lock:
            if not requested:
                app.logger.warning("Server shutdown requested by a verified administrator")
                schedule()
                requested = True
        return empty(204)
