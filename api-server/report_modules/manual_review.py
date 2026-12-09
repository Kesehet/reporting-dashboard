"""Manual Review reporting from Journey Manager workflow history."""
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import re
from threading import Lock

from flask import Blueprint, current_app, jsonify, request
from requests import RequestException, Timeout

from authentication import request_identity, unauthorized, verify_microsoft_token, verify_token
from role_filter import all_groups
from jm_endpoints import JM_RETENTION_DAYS


manual_review_api = Blueprint("manual_review", __name__)
REVIEW_STEPS = {"review application", "application review", "manual review"}
OUTCOMES = {
    "approve": "Approved", "approved": "Approved",
    "deny": "Denied", "denied": "Denied", "decline": "Denied", "declined": "Denied",
    "reject": "Denied", "rejected": "Denied",
}
JOB_PAGE_SIZE = 20
DETAIL_BATCH_SIZE = 10
# Bound concurrent cache misses without retaining an unbounded date-lock map.
_DAILY_CACHE_LOCKS = tuple(Lock() for _ in range(64))


class WorkspaceReportError(Exception):
    """A safe reason for a failed Workspace request."""


def normalized(value):
    return str(value if value is not None else "").strip().lower()


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def decision(record):
    for field in ("result", "stepResult", "actionResult", "route", "decision", "outcome"):
        value = OUTCOMES.get(normalized(record.get(field)))
        if value:
            return value
    return None


def query_jobs(workspace, payload, stage):
    offset = 0
    while True:
        try:
            response = workspace.session.post(
                workspace.base_url.rstrip("/") + "/secure/api/v1/job/query",
                json={**payload, "fetchOffset": offset},
                timeout=None,
                allow_redirects=False,
            )
        except Timeout:
            raise Timeout(f"Workspace {stage} timed out at offset {offset}") from None
        status = response.status_code
        if 300 <= status < 400 or status in (401, 403):
            raise WorkspaceReportError(
                f"Journey Manager did not authorize the {stage} (HTTP {status})."
            )
        if status != 200:
            raise WorkspaceReportError(
                f"Journey Manager rejected the {stage} (HTTP {status})."
            )
        try:
            data = response.json()
        except ValueError:
            raise WorkspaceReportError(f"Journey Manager {stage} returned a non-JSON response.") from None
        rows = data.get("result") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise WorkspaceReportError(f"Journey Manager {stage} did not contain a result list.")
        total = data.get("totalCount")
        if not rows:
            if isinstance(total, int) and offset < total:
                raise WorkspaceReportError(f"Journey Manager returned an incomplete {stage}.")
            return
        yield from rows
        offset += len(rows)
        if isinstance(total, int) and offset >= total:
            return
        if offset >= 20000:
            raise WorkspaceReportError("Workspace range is too large. Select a shorter date range.")


def job_rows(workspace, start, end, *, cache_stages=False):
    """Scan once, and reuse each validated detail batch on a later retry."""
    from cache_manager import get_cached_item, set_cached_item

    prefix = ("Manual Review Workspace stage v1", str(workspace.base_url),
              str(getattr(workspace, "username", "")), str(start), str(end))
    logged_in = False

    def ensure_login():
        nonlocal logged_in
        if not logged_in:
            if not workspace.login(timeout=None):
                raise WorkspaceReportError("Journey Manager Workspace sign-in failed.")
            logged_in = True

    date_filter = {
        "operator": "and",
        "criteria": [f"timeCreated >= '{start}'", f"timeCreated < '{end}'"],
    }
    sorts = ["timeCreated asc", "jobRefNumber asc"]
    scan_key = (*prefix, "references")
    references = get_cached_item(*scan_key) if cache_stages else None
    if not isinstance(references, list):
        ensure_login()
        summaries = query_jobs(workspace, {
            "attributes": ["jobRefNumber", "steps"],
            "filters": [date_filter],
            "sorts": sorts,
            "fetchLimit": JOB_PAGE_SIZE,
        }, "job history scan")
        found = {}
        for job in summaries:
            if not any(normalized(step.get("name")) in REVIEW_STEPS for step in job.get("steps") or []):
                continue
            reference = job.get("jobRefNumber")
            if not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", reference):
                raise WorkspaceReportError("Journey Manager returned an invalid review job reference.")
            found[reference] = None
        references = list(found)
        if cache_stages:
            set_cached_item(references, *scan_key)
    if cache_stages:
        print(f"Manual Review {start}: {len(references)} review job references", flush=True)

    for offset in range(0, len(references), DETAIL_BATCH_SIZE):
        batch = references[offset:offset + DETAIL_BATCH_SIZE]
        key = (*prefix, "details", tuple(batch))
        details = get_cached_item(*key) if cache_stages else None
        if not isinstance(details, list) or {job.get("jobRefNumber") for job in details} != set(batch):
            ensure_login()
            reference_list = ", ".join(f"'{reference}'" for reference in batch)
            details = list(query_jobs(workspace, {
                "attributes": [
                    "jobKey", "jobRefNumber", "status", "timeFinished", "timeCreated",
                    "steps", "comments", "properties", "txns", "txns.comments", "txns.properties",
                ],
                "filters": [
                    date_filter,
                    {"operator": "and", "criteria": [f"jobRefNumber IN ({reference_list})"]},
                ],
                "sorts": sorts,
                "fetchLimit": DETAIL_BATCH_SIZE,
            }, "review detail query"))
            if {job.get("jobRefNumber") for job in details} != set(batch):
                raise WorkspaceReportError("Journey Manager returned incomplete review details. Rerun the report.")
            if cache_stages:
                set_cached_item(details, *key)
        yield from details


def submission_ids(value):
    if isinstance(value, str) and value:
        return {value}
    if isinstance(value, dict):
        return {value[key] for key in ("submitKey", "trackingCode")
                if isinstance(value.get(key), str) and value[key]}
    return set()


def tracking_code(job, transactions):
    start_keys = {
        identifier
        for step in job.get("steps") or [] if normalized(step.get("type")) == "start"
        for action in step.get("jobActions") or []
        for identifier in submission_ids(action.get("submission"))
    }
    candidates = [job.get("jobRefNumber")]
    candidates.extend(
        (txn.get("properties") or {}).get("Link.FnbDashboardTrackingCode")
        for txn in transactions
    )
    candidates.extend(
        txn.get("trackingCode") for txn in transactions
        if txn.get("submitKey") in start_keys or txn.get("trackingCode") in start_keys
    )
    for value in candidates:
        if isinstance(value, str) and re.fullmatch(r"[BC]-[A-Z0-9]+", value, re.IGNORECASE):
            return value.upper()
    return None


def workspace_channel(job, transactions):
    values = {
        normalized((record.get("properties") or {}).get("isBankerAssisted"))
        for record in [job, *transactions]
    }
    channels = set()
    if values & {"true", "1", "yes"}:
        channels.add("In-Branch")
    if values & {"false", "0", "no"}:
        channels.add("Online")
    return next(iter(channels)) if len(channels) == 1 else None


def workflow_decision(steps, index):
    """Infer a decision only from an executed, unambiguous downstream branch."""
    outcomes = set()
    for step in steps[index + 1:]:
        name = normalized(step.get("name"))
        if name in REVIEW_STEPS:
            break
        outcome = {
            "approve application": "Approved",
            "decline application": "Denied",
        }.get(name)
        if outcome and normalized(step.get("status")) in {"in progress", "completed"}:
            outcomes.add(outcome)
    return next(iter(outcomes)) if len(outcomes) == 1 else None


def review_visits(job, transactions, now):
    steps = job.get("steps") or []
    only_review = sum(normalized(step.get("name")) in REVIEW_STEPS for step in steps) == 1
    for index, step in enumerate(steps):
        if normalized(step.get("name")) not in REVIEW_STEPS:
            continue
        actions = step.get("jobActions") or []
        action_keys = {action["jobActionKey"] for action in actions if action.get("jobActionKey")}
        submissions = {identifier for action in actions
                       for identifier in submission_ids(action.get("submission"))}
        tasks = [
            txn for txn in transactions
            if txn.get("submitKey") in submissions or txn.get("trackingCode") in submissions
            or txn.get("jobActionKey") in action_keys
        ]
        if not tasks and only_review:
            candidates = [
                txn for txn in transactions
                if normalized(txn.get("groupName")) == "manual review"
                or normalized(txn.get("taskType")) == "review"
            ]
            if len(candidates) == 1:
                tasks = candidates
        started = timestamp(step.get("timeCreated"))
        action_times = [timestamp(action.get("timeActionExecuted")) for action in actions]
        task_times = [timestamp(task.get("timeCreated") or task.get("timeRequest")) for task in tasks]
        started = min(filter(None, [started, *action_times, *task_times]), default=None)
        step_status = normalized(step.get("status"))
        # Some definitions include future steps with a creation timestamp.
        # A pending/unreached step alone is not evidence of manual review.
        if not tasks and not any(action_times) and step_status not in {
            "ready", "assigned", "in progress", "completed", "expired"
        }:
            continue

        completed_tasks = [
            task for task in tasks
            if timestamp(task.get("timeCompleted")) or normalized(task.get("formStatus")) == "completed"
        ]
        completed_tasks.sort(
            key=lambda task: timestamp(task.get("timeCompleted")) or datetime.min.replace(tzinfo=timezone.utc)
        )
        finished = timestamp(step.get("timeFinished") or step.get("timeCompleted"))
        if not finished and step_status == "completed" and completed_tasks:
            finished = timestamp(completed_tasks[-1].get("timeCompleted"))
        outcome = decision(step) or next(
            (value for action in reversed(actions) if (value := decision(action))), None
        )
        if not outcome and step_status == "completed":
            outcome = workflow_decision(steps, index)
        reviewer = step.get("userLoginName") or (
            completed_tasks[-1].get("userLoginName") if completed_tasks else None
        )
        if not reviewer and len(tasks) == 1:
            reviewer = tasks[0].get("userLoginName")

        task_ids = {
            key for task in tasks for key in (task.get("submitKey"), task.get("trackingCode")) if key
        }
        comments = [comment for task in tasks for comment in task.get("comments") or []]
        comments.extend(
            comment for comment in job.get("comments") or []
            if comment.get("jobActionKey") in action_keys
            or comment.get("trackingCode") in task_ids
            or comment.get("submitKey") in task_ids
            or (only_review and normalized(comment.get("jobStep")) == normalized(step.get("name")))
        )
        notes = list(dict.fromkeys(
            comment["message"] for comment in comments
            if isinstance(comment.get("message"), str) and comment["message"].strip()
        ))
        active = step_status in {"ready", "in progress", "assigned"} and not finished
        end = finished or (now if active else None)
        duration = int((end - started).total_seconds()) if started and end and end >= started else None
        yield {
            "started": started, "finished": finished, "duration": duration,
            "outcome": outcome, "reviewer": reviewer, "notes": notes, "active": active,
            "matched_tasks": tasks, "step_status": step_status,
        }


def build_report(jobs, now, *, include_merge_metadata=False):
    by_application = defaultdict(list)
    seen_jobs = set()
    for job in jobs:
        key = job.get("jobKey") or job.get("jobRefNumber")
        if key and key in seen_jobs:
            continue
        if key:
            seen_jobs.add(key)
        transactions = job.get("txns") or []
        code = tracking_code(job, transactions)
        if not code:
            continue
        finished = timestamp(job.get("timeFinished")) if normalized(job.get("status")) == "completed" else None
        observed_at = timestamp(job.get("_manualReviewCapturedAt")) or now
        for visit in review_visits(job, transactions, min(now, observed_at)):
            visit["archived"] = bool(job.get("_manualReviewCapturedAt"))
            visit["channel"] = workspace_channel(job, transactions)
            visit["application_finished"] = finished
            by_application[code].append(visit)

    rows = []
    for code, visits in sorted(by_application.items()):
        visits.sort(key=lambda visit: visit["started"] or datetime.min.replace(tzinfo=timezone.utc))
        latest = visits[-1]
        completed = (
            latest["finished"] is not None
            and latest["application_finished"] is not None
            and latest["application_finished"] >= latest["finished"]
            and not any(visit["active"] for visit in visits)
        )
        row = {
            "application_id": code,
            "application_type": "Business" if code.startswith("B-") else "Consumer",
            "channel": latest["channel"],
            "outcome": latest["outcome"],
            "reviewer": latest["reviewer"],
            "notes": list(dict.fromkeys(note for visit in visits for note in visit["notes"])),
            "duration_seconds": sum(visit["duration"] for visit in visits)
            if all(visit["duration"] is not None for visit in visits) else None,
            "in_review": any(visit["active"] for visit in visits),
            "completed": completed,
            "archived": latest.get("archived", False),
        }
        if include_merge_metadata:
            row["_latest_review_started"] = latest["started"].isoformat() if latest["started"] else None
            row["_review_notes"] = [{"started": visit["started"].isoformat() if visit["started"] else None,
                                     "notes": visit["notes"]} for visit in visits]
        rows.append(row)
    return rows


def archived_review_jobs(connection, start, end):
    """Read saved job snapshots, using job creation rather than anchor transaction date."""
    from report_modules.workspace_archive import ARCHIVE_KEY, TABLE, decode_dump

    days = [(start + timedelta(days=offset)).isoformat()
            for offset in range((end - start).days)]
    if not days:
        return []
    # The archive writer serializes compact JSON. A conservative SQL date
    # prefilter avoids returning unrelated dumps; validate job dates in Python.
    predicates = " OR ".join("CAST(dump AS nvarchar(max)) LIKE ?" for _ in days)
    params = (f'%"{ARCHIVE_KEY}"%', *[f'%"{day}%' for day in days])
    cursor = connection.cursor()
    latest = {}
    try:
        cursor.execute(
            f"SELECT dump FROM {TABLE} WHERE CAST(dump AS nvarchar(max)) LIKE ? "
            f"AND ({predicates})", params,
        )
        while True:
            batch = cursor.fetchmany(100)
            if not batch:
                break
            for (dump,) in batch:
                _, snapshots = decode_dump(dump)
                for snapshot in snapshots:
                    job = snapshot.get("job")
                    if not isinstance(job, dict) or not job.get("steps"):
                        continue
                    created = timestamp(job.get("timeCreated"))
                    captured = timestamp(snapshot.get("capturedAt"))
                    ref = job.get("jobRefNumber")
                    if not ref or not captured or not created or not start <= created.date() < end:
                        continue
                    if ref not in latest or captured > latest[ref][0]:
                        latest[ref] = (captured, job)
    finally:
        cursor.close()
    return [{**job, "_manualReviewCapturedAt": captured.isoformat()}
            for captured, job in latest.values()]


def load_archived_reviews(start, end):
    from DB import SQLConn
    sql = SQLConn()
    try:
        sql.connect()
        if not sql.connection:
            raise RuntimeError("Reporting database connection unavailable.")
        return archived_review_jobs(sql.connection, start, end)
    finally:
        sql.disconnect()


def combine_review_jobs(archived, live):
    # Live history is authoritative when both sources contain the same job.
    jobs = {job["jobRefNumber"]: job for job in archived}
    for job in live:
        jobs[job["jobRefNumber"]] = job
    return list(jobs.values())


def persist_live_reviews(jobs):
    """Best-effort archive persistence; never fail a successful live report."""
    if not jobs:
        return True
    from DB import SQLConn
    from report_modules.workspace_archive import ensure_archive, save_snapshot, sql_error_diagnostic
    sql = None
    success = True
    try:
        sql = SQLConn()
        sql.connect()
        if not sql.connection:
            raise RuntimeError("Reporting database connection unavailable.")
        ensure_archive(sql.connection)
        for job in jobs:
            try:
                save_snapshot(sql.connection, job["jobRefNumber"], job)
            except Exception as error:
                success = False
                diagnostic = sql_error_diagnostic(error)
                current_app.logger.error("Manual Review snapshot write failed: %s", diagnostic)
                if "category=permission denied" in diagnostic or (
                    "SQLSTATE=42000" in diagnostic and
                    re.search(r"(?:native=|,)229(?:,|;)", diagnostic)
                ):
                    # SQL Server rejected a write to the shared archive table.
                    # Do not repeat the same denied operation for every job.
                    break
    except Exception as error:
        success = False
        current_app.logger.error("Manual Review archive connection failed: %s", sql_error_diagnostic(error))
    finally:
        if sql is not None:
            try:
                sql.disconnect()
            except Exception as error:
                success = False
                current_app.logger.error("Manual Review archive cleanup failed: %s", sql_error_diagnostic(error))
    return success


def channels_for(codes):
    if not codes:
        return {}
    from DB import SQLConn

    sql = SQLConn()
    channels = defaultdict(set)
    sql.connect()
    try:
        cursor = sql.connection.cursor()
        for offset in range(0, len(codes), 500):
            batch = codes[offset:offset + 500]
            placeholders = ", ".join("?" for _ in batch)
            cursor.execute(
                "SELECT DISTINCT eCATrackingCode, APPLICATION_TYPE "
                "FROM [DigitalReport].[dbo].[Transactions] "
                f"WHERE eCATrackingCode IN ({placeholders})",
                tuple(batch),
            )
            for tracking, application_type in cursor.fetchall():
                channel = {"online": "Online", "banker assisted": "In-Branch"}.get(
                    normalized(application_type)
                )
                if channel:
                    channels[tracking.upper()].add(channel)
    finally:
        sql.disconnect()
    return {code: next(iter(values)) for code, values in channels.items() if len(values) == 1}


@manual_review_api.after_request
def no_store(response):
    response.headers["Cache-Control"] = "private, no-store"
    return response


@manual_review_api.get("/reports/manual-review")
def manual_review():
    print("Manual Review request received", flush=True)
    msal = request.headers.get("X-MSAL-ID-Token", "").strip()
    if msal:
        authorized = verify_microsoft_token(msal) is not None
    else:
        identity = verify_token(request.headers.get("Authorization")) or {}
        authorized = identity.get("role") in all_groups
    if not authorized:
        current_app.logger.warning("Manual Review request rejected: authentication failed")
        return unauthorized()

    try:
        start = date.fromisoformat(request.args.get("start_date", ""))
        end = date.fromisoformat(request.args.get("end_date", ""))
        if not 0 <= (end - start).days < 31:
            raise ValueError
        end_exclusive = end + timedelta(days=1)
    except (ValueError, OverflowError):
        return jsonify(error="Select an application creation date range of 1 to 31 days."), 400

    merge_metadata = request.args.get("daily_batch") == "true"
    print(f"Manual Review {start} through {end}: authorized", flush=True)
    if start == end:
        return cached_review_day(start, merge_metadata)
    return load_review_report(start, end_exclusive, merge_metadata)


@manual_review_api.post("/internal/cache/manual-review")
def warm_manual_review_day():
    """Local cache generator only; return status rather than report contents."""
    from flask import g
    if request.remote_addr not in ("127.0.0.1", "::1") or (request_identity() or {}).get("role") != "api_key":
        return unauthorized()
    g.usage_identity = "api_key"
    try:
        day = date.fromisoformat(request.args.get("start_date", ""))
        if day != date.fromisoformat(request.args.get("end_date", "")):
            raise ValueError
    except (ValueError, OverflowError):
        return jsonify(error="Select one date."), 400
    response = cached_review_day(day, True, retry_archive=True)
    if isinstance(response, tuple) or response.status_code != 200:
        return jsonify(error="Manual Review cache generation failed."), 502
    payload = response.get_json()
    incomplete = bool(payload.get("incomplete") or payload.get("channel_lookup_failed"))
    return jsonify(warmed=not incomplete, incomplete=incomplete,
                   archive_saved=payload.get("archive_saved"))


def review_day_response(payload, merge_metadata):
    if merge_metadata:
        return jsonify(payload)
    # Keep the original API contract for callers that do not request merge metadata.
    return jsonify({**payload, "rows": [
        {key: value for key, value in row.items()
         if key not in ("_latest_review_started", "_review_notes")}
        for row in payload["rows"]
    ]})


def cached_review_day(day, merge_metadata, *, retry_archive=False):
    """Reuse complete day responses in the standard, restart-cleared chart cache."""
    from cache_manager import get_cached_item, set_cached_item

    key = ("Manual Review daily v3", day.isoformat())

    def cached_payload():
        payload = get_cached_item(*key)
        if (isinstance(payload, dict) and (not retry_archive or payload.get("archive_saved") is True)
                and isinstance(payload.get("rows"), list) and not payload.get("incomplete")
                and (not retry_archive or not payload.get("channel_lookup_failed"))):
            return payload
        return None

    payload = cached_payload()
    if payload is not None:
        print(f"Manual Review {day}: report cache HIT ({len(payload['rows'])} rows)", flush=True)
        return review_day_response(payload, merge_metadata)

    print(f"Manual Review {day}: report cache MISS (waiting for date lock)", flush=True)
    # A cache miss for this day has at most one active loader per process.
    # Do not supersede a slow Workspace request and start a duplicate scan.
    lock = _DAILY_CACHE_LOCKS[hash(key) % len(_DAILY_CACHE_LOCKS)]
    lock.acquire()
    try:
        payload = cached_payload()
        if payload is not None:
            print(f"Manual Review {day}: report cache HIT after wait", flush=True)
            return review_day_response(payload, merge_metadata)

        response = load_review_report(day, day + timedelta(days=1), True)
        if isinstance(response, tuple) or response.status_code != 200:
            status = response[1] if isinstance(response, tuple) else response.status_code
            current_app.logger.warning("Manual Review %s failed (HTTP %s)", day, status)
            return response
        payload = response.get_json()
        # Complete report rows are useful even when the independent archive write failed.
        # Explicit cache-generator reruns retry persistence using cached Workspace jobs.
        if not payload.get("incomplete") and isinstance(payload.get("rows"), list):
            set_cached_item(payload, *key)
        print(f"Manual Review {day}: returning {len(payload.get('rows', []))} rows; incomplete={bool(payload.get('incomplete'))}", flush=True)
        return review_day_response(payload, merge_metadata)
    finally:
        lock.release()


def cached_live_review_jobs(workspace, start, end):
    from cache_manager import get_cached_item, set_cached_item
    key = ("Manual Review Workspace jobs v1", str(workspace.base_url), str(workspace.username),
           start.isoformat(), end.isoformat())
    cached = get_cached_item(*key)
    if isinstance(cached, list):
        print(f"Manual Review {start}: Workspace cache HIT ({len(cached)} jobs)", flush=True)
        return cached
    print(f"Manual Review {start}: Workspace cache MISS", flush=True)
    jobs = list(job_rows(workspace, start, end, cache_stages=True))
    set_cached_item(jobs, *key)
    return jobs


def load_review_report(start, end_exclusive, merge_metadata):
    from DB import WorkspaceExtract

    now = datetime.now(timezone.utc)
    cutoff = now.date() - timedelta(days=JM_RETENTION_DAYS)
    archived = []
    live = []
    historical = start <= cutoff
    archive_read_failed = False
    if historical:
        try:
            archived = load_archived_reviews(start, min(end_exclusive, cutoff + timedelta(days=1)))
        except Exception as error:
            current_app.logger.error("Manual Review archive lookup failed: %s", type(error).__name__)
            if end_exclusive <= cutoff:
                return jsonify(error="Archived Manual Review history could not be loaded."), 503
            archive_read_failed = True

    try:
        if end_exclusive > cutoff:
            workspace = WorkspaceExtract(setup_table=False)
            try:
                live = cached_live_review_jobs(workspace, max(start, cutoff), end_exclusive)
            finally:
                if workspace.session is not None:
                    workspace.session.close()
        rows = build_report(combine_review_jobs(archived, live), now, include_merge_metadata=merge_metadata)
    except WorkspaceReportError as error:
        current_app.logger.warning("Manual Review Workspace query failed: %s", error)
        return jsonify(error=str(error)), 502
    except Timeout as error:
        current_app.logger.warning("Manual Review query timed out: %s", error)
        return jsonify(error="Journey Manager job history request timed out. Try a shorter date range."), 504
    except (RequestException, ValueError, TypeError, AttributeError) as error:
        current_app.logger.warning("Manual Review Workspace query failed: %s", type(error).__name__)
        return jsonify(error="Journey Manager could not return the Manual Review history."), 502

    try:
        archive_saved = persist_live_reviews(live)
    except Exception as error:
        # Even an unexpected archive helper error must not discard live rows.
        archive_saved = False
        current_app.logger.error("Manual Review archive unavailable: %s", type(error).__name__)
    channels_failed = False
    try:
        channels = channels_for([row["application_id"] for row in rows if not row["channel"]])
    except Exception as error:
        current_app.logger.error("Manual Review channel lookup failed: %s", type(error).__name__)
        channels = {}
        channels_failed = True

    for row in rows:
        row["channel"] = row["channel"] or channels.get(row["application_id"], "Unknown")
    current_app.logger.info("Manual Review report ready (start=%s, rows=%s, archive_saved=%s)",
                            start.isoformat(), len(rows), archive_saved)
    # A successful archive read is not proof that all historical jobs were
    # captured before JM purged them. Keep coverage separate from HTTP success.
    history_coverage = ("archive_only" if end_exclusive <= cutoff else
                        "retention_boundary" if historical else "live")
    return jsonify(rows=rows, historical=historical,
                   created_from=start.isoformat(),
                   created_through=(end_exclusive - timedelta(days=1)).isoformat(),
                   history_coverage=history_coverage,
                   archive_job_count=len(archived),
                   archive_saved=archive_saved,
                   **({"incomplete": True} if archive_read_failed else {}),
                   **({"channel_lookup_failed": True} if channels_failed else {}))
