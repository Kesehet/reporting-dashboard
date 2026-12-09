"""Shared per-day report work, independent of the requesting HTTP connection."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from uuid import uuid4
import logging

logger = logging.getLogger(__name__)


class ReportJobs:
    def __init__(self, workers=3, capacity=128, retained=128):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="report-job")
        self.capacity = capacity
        self.retained = retained
        self.lock = Lock()
        self.active = {}
        self.jobs = OrderedDict()

    def start(self, kind, key, loader):
        with self.lock:
            if key in self.active:
                return self._snapshot(self.jobs[self.active[key]])
            if len(self.active) >= self.capacity:
                raise OverflowError("Report queue is full")
            job = {"id": uuid4().hex, "kind": kind, "status": "queued"}
            self.jobs[job["id"]] = job
            self.active[key] = job["id"]
            self.pool.submit(self._run, key, job, loader)
            return self._snapshot(job)

    def _run(self, key, job, loader):
        with self.lock:
            job["status"] = "running"
        try:
            result = loader()
            if not isinstance(result, dict) or result.get("error") or result.get("status") == "error":
                raise ValueError("Invalid report response")
            status = "complete" if not result.get("incomplete") else "incomplete"
        except Exception as error:
            logger.warning("Report job failed (kind=%s, reason=%s)", job["kind"], type(error).__name__)
            result = None
            status = "failed"
        with self.lock:
            job["status"] = status
            if result is not None:
                job["result"] = result
            self.active.pop(key, None)
            self.jobs.move_to_end(job["id"])
            finished = [ident for ident, entry in self.jobs.items()
                        if entry["status"] not in ("queued", "running")]
            for ident in finished[:-self.retained]:
                self.jobs.pop(ident, None)

    @staticmethod
    def _snapshot(job):
        return dict(job)

    def get(self, kind, ident):
        with self.lock:
            job = self.jobs.get(ident)
            return self._snapshot(job) if job and job["kind"] == kind else None


report_jobs = ReportJobs()
