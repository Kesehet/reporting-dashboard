"""Operator-only, read-only reconciliation of Manual Review and Workspace task IDs."""
import argparse
import json
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from jm_endpoints import JM_RETENTION_DAYS
from report_modules.manual_review import (
    build_report, combine_review_jobs, job_rows, load_archived_reviews,
    normalized, review_visits, timestamp, tracking_code,
)

CODE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def task_code(value):
    return value.upper() if isinstance(value, str) and CODE.fullmatch(value) else None


def reconciliation(jobs, now, workspace_ids=None):
    rows = build_report(jobs, now)
    evidence = defaultdict(lambda: {"live": False, "archive": False, "completed_tasks": set(),
                                    "archived_completed_tasks": set(), "other_tasks": set(),
                                    "step_statuses": set(), "completed_tasks_without_id": 0})
    for job in jobs:
        txns = job.get("txns") or []
        code = tracking_code(job, txns)
        if not code:
            continue
        archived = bool(job.get("_manualReviewCapturedAt"))
        for visit in review_visits(job, txns, min(now, timestamp(job.get("_manualReviewCapturedAt")) or now)):
            item = evidence[code]
            item["archive" if archived else "live"] = True
            item["step_statuses"].add(visit["step_status"])
            for task in visit["matched_tasks"]:
                identifier = task_code(task.get("trackingCode"))
                completed = normalized(task.get("formStatus")) == "completed"
                if completed:
                    if identifier:
                        item["archived_completed_tasks" if archived else "completed_tasks"].add(identifier)
                    else:
                        item["completed_tasks_without_id"] += 1
                elif identifier:
                    item["other_tasks"].add(identifier)

    details = []
    live_ids = set()
    for row in rows:
        code = row["application_id"]
        item = evidence[code]
        live_ids.update(item["completed_tasks"])
        details.append({
            "application_id": code,
            "application_completed": row["completed"],
            "in_review": row["in_review"],
            **{key: sorted(value) if isinstance(value, set) else value for key, value in item.items()},
        })
    result = {
        "report_applications": len(rows),
        "applications_completed_after_review": sum(row["completed"] for row in rows),
        "live_linked_completed_task_count": len(live_ids),
        "live_linked_completed_task_ids": sorted(live_ids),
        "applications_without_live_completed_task": [
            item["application_id"] for item in details if not item["completed_tasks"]
        ],
        "applications": details,
    }
    if workspace_ids is not None:
        supplied = {task_code(code) for code in workspace_ids}
        if None in supplied:
            raise ValueError("Invalid Workspace task tracking code.")
        result["workspace_comparison"] = {
            "workspace_task_count": len(supplied),
            "workspace_only_task_ids": sorted(supplied - live_ids),
            "report_only_live_completed_task_ids": sorted(live_ids - supplied),
            "applications_without_matching_workspace_task": [
                item["application_id"] for item in details
                if not supplied.intersection(item["completed_tasks"])
            ],
        }
    return result


def fetch_jobs(start, end, now):
    """Match report creation-date windows; never write snapshots or use response cache."""
    from DB import WorkspaceExtract

    cutoff = now.date() - timedelta(days=JM_RETENTION_DAYS)
    jobs = {}
    day = start
    while day <= end:
        next_day = day + timedelta(days=1)
        archived = load_archived_reviews(day, next_day) if day <= cutoff else []
        live = []
        if day >= cutoff:
            workspace = WorkspaceExtract(setup_table=False)
            try:
                live = list(job_rows(workspace, day, next_day))
            finally:
                if workspace.session is not None:
                    workspace.session.close()
        for job in combine_review_jobs(archived, live):
            ref = job["jobRefNumber"]
            if ref not in jobs or not job.get("_manualReviewCapturedAt"):
                jobs[ref] = job
        day = next_day
    return list(jobs.values())


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start", type=date.fromisoformat)
    parser.add_argument("end", type=date.fromisoformat)
    parser.add_argument("--workspace-ids", type=Path, help="Text file with one completed task tracking code per line")
    parser.add_argument("--output", type=Path, required=True, help="New local JSON diagnostic file")
    args = parser.parse_args(argv)
    if not 0 <= (args.end - args.start).days < 31:
        parser.error("Select a creation date range of 1 to 31 days.")
    supplied = None
    if args.workspace_ids:
        supplied = [line.strip() for line in args.workspace_ids.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        if any(task_code(code) is None for code in supplied):
            parser.error("Workspace IDs file must contain only task tracking codes, one per line.")
    if args.output.exists():
        parser.error("Choose a new output filename.")
    now = datetime.now(timezone.utc)
    result = reconciliation(fetch_jobs(args.start, args.end, now), now, supplied)
    result.update({"created_from": args.start.isoformat(), "created_through": args.end.isoformat(),
                   "observed_at": now.isoformat(),
                   "scope": "Report job creation dates; Workspace view filters may differ. Fresh read, not the cached UI snapshot."})
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
    print("Manual Review reconciliation saved:", args.output)
    return 0
