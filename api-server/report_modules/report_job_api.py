"""Short HTTP requests for the existing Transaction Logger and Manual Review."""
from datetime import date
import re

from flask import Blueprint, current_app, g, jsonify, request
from authentication import request_identity, unauthorized, verify_microsoft_token, verify_token
from role_filter import all_groups
from report_modules.report_jobs import report_jobs

report_job_api = Blueprint("report_jobs", __name__)
KINDS = ("transactions", "manual-review")
FORMS = {
    "fnb-biz-dev", "fnb-biz-dev-receipt", "sb-review", "fnb-consumer",
    "fnb-consumer-receipt", "fnb-consumer-review", "fnb-consumer-rev-rcp",
    "fnb-consumer-rev-rc", "fnb-sb-receipt", "fnbsupport", "fnb-warehouse",
    "fnb-dashboard", "workspaces", "sb-coapplicant", "sb-postapproval", "sb-primary",
}


@report_job_api.after_request
def no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


def access(kind):
    # Preserve the existing stricter Manual Review session check.
    # The local cache generator may warm either report, but receives status only.
    if request.headers.get("X-API-KEY"):
        identity = request_identity()
        if (identity or {}).get("role") == "api_key":
            if kind == "manual-review" and request.remote_addr not in ("127.0.0.1", "::1"):
                return None
            g.usage_identity = "api_key"
            return "generator" if kind == "manual-review" or (
                request.remote_addr in ("127.0.0.1", "::1")
                and request.headers.get("X-Usage-Source") == "cache-generator") else "reader"
    if kind == "manual-review":
        msal = request.headers.get("X-MSAL-ID-Token", "").strip()
        valid = (verify_microsoft_token(msal) is not None) if msal else (
            (verify_token(request.headers.get("Authorization")) or {}).get("role") in all_groups)
        return "reader" if valid else None
    identity = request_identity()
    if identity:
        g.usage_identity = identity.get("role", "session")
        return "reader"
    return None


def tx_params(day, form):
    return {"start_date": day, "end_date": day, "form_code": form,
            "include_transaction_ids": "true", "allow_partial": "true",
            "showComma": "false", "eCATrackingCode": "%"}


def cache_key(kind, day, form):
    if kind == "manual-review":
        return ("Manual Review daily v4", day)
    return ("Transaction Logger", day, day, tx_params(day, form))


def cached_day(kind, day, form, generator=False):
    from cache_manager import get_cached_item
    result = get_cached_item(*cache_key(kind, day, form))
    if not isinstance(result, dict) or not isinstance(result.get("rows"), list) or result.get("incomplete"):
        return None
    if kind == "manual-review" and generator and (
        result.get("archive_saved") is not True or result.get("channel_lookup_failed")
    ):
        return None
    return result


def load_day(app, kind, day, form, generator):
    with app.app_context():
        if kind == "manual-review":
            from report_modules.manual_review import cached_review_day
            response = cached_review_day(date.fromisoformat(day), True, retry_archive=generator)
            if isinstance(response, tuple) or response.status_code != 200:
                raise RuntimeError("Manual Review day failed")
            return response.get_json()
        # Transaction Logger's chart branch only calls JM; no SQL connection needed.
        from cache_manager import get_cached_item, set_cached_item
        from report_modules.search_txn import search_txn
        from helper.chat_serve import _acquire_or_wait_for_slot, _chart_key, _INFLIGHT, _INFLIGHT_LOCK
        params = tx_params(day, form)
        args = cache_key(kind, day, form)
        gate = _chart_key("Transaction Logger", day, day, params)
        role, event = _acquire_or_wait_for_slot(gate, wait_indefinitely=True)
        if role != "owner":
            cached = get_cached_item(*args)
            if cached is not None:
                return cached
            # The previous legacy chart request failed; let an explicit retry start again.
            raise RuntimeError("Previous transaction job did not complete")
        try:
            cached = get_cached_item(*args)
            if cached is not None:
                return cached
            result = search_txn(params, day, day, False)
            if isinstance(result, dict) and not result.get("incomplete"):
                set_cached_item(result, *args)
            return result
        finally:
            with _INFLIGHT_LOCK:
                current = _INFLIGHT.get(gate)
                if current and current.get("event") is event:
                    _INFLIGHT.pop(gate, None)
                event.set()


def job_response(job, mode):
    result = dict(job)
    result.pop("kind", None)
    if mode == "generator":
        payload = result.pop("result", None)
        if payload is not None:
            result["archive_saved"] = payload.get("archive_saved")
            if payload.get("channel_lookup_failed"):
                result["status"] = "incomplete"
    return jsonify(result)


@report_job_api.post("/reports/jobs/<kind>")
def start_report_job(kind):
    if kind not in KINDS:
        return jsonify(error="Unknown report"), 404
    mode = access(kind)
    if not mode:
        return unauthorized()
    args = request.get_json(silent=True)
    if not isinstance(args, dict):
        return jsonify(error="Invalid report request"), 400
    try:
        day = date.fromisoformat(args.get("day", "")).isoformat()
        if day != args.get("day") or day == date.max.isoformat():
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        return jsonify(error="Invalid report date"), 400
    form = args.get("form_code", "fnb-consumer") if kind == "transactions" else ""
    if kind == "transactions" and (not isinstance(form, str) or form not in FORMS):
        return jsonify(error="Invalid form"), 400
    generator = mode == "generator"
    cached = cached_day(kind, day, form, generator)
    if cached is not None:
        return job_response({"status": "complete", "result": cached}, mode)
    app = current_app._get_current_object()
    try:
        job = report_jobs.start(kind, (kind, day, form),
                                lambda: load_day(app, kind, day, form, generator))
    except OverflowError:
        return jsonify(error="Report queue is busy. Please retry."), 503
    return job_response(job, mode)


@report_job_api.get("/reports/jobs/<kind>/<ident>")
def poll_report_job(kind, ident):
    if kind not in KINDS or not re.fullmatch(r"[0-9a-f]{32}", ident):
        return jsonify(error="Unknown report job"), 404
    mode = access(kind)
    if not mode:
        return unauthorized()
    job = report_jobs.get(kind, ident)
    if job is None:
        return jsonify(error="Report job no longer exists. Please retry."), 404
    return job_response(job, mode)
