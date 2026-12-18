"""Warm default report dates before replaying the regular chart URL list."""
import os
import sys
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from urllib.parse import urlencode, parse_qs, urlsplit
import requests
from config import load_runtime_environment
from metrics import update_metrics

BASE_URL = "http://127.0.0.1:5000"


def resolve_url_placeholders(url, today=None):
    today = today or datetime.today().date()
    return re.sub(r"__OFFSET_(-?\d+)__",
                  lambda match: (today + timedelta(days=int(match.group(1)))).isoformat(), url)


def strip_api_key_query(url_path):
    """Remove outdated URL credentials while preserving other encoded filters."""
    path, separator, query = url_path.partition("?")
    if not separator:
        return url_path
    filters = [part for part in query.split("&") if part.split("=", 1)[0].lower() != "api_key"]
    return path + ("?" + "&".join(filters) if filters else "")


def default_report_requests(today):
    """Match the two UI defaults exactly: today and the previous six dates."""
    review, transactions = [], []
    for offset in range(7):
        day = (today - timedelta(days=offset)).isoformat()
        dates = {"start_date": day, "end_date": day}
        review.append(("POST", "/internal/cache/manual-review?" + urlencode(dates)))
        # Parameter insertion order must match ChartDataService, since the existing
        # chart cache hashes the ordered request dictionary.
        transactions.append(("GET", "/charts/Transaction%20Logger?" + urlencode({
            **dates, "form_code": "fnb-consumer", "include_transaction_ids": "true",
            "allow_partial": "true", "showComma": "false", "eCATrackingCode": "%",
        })))
    return review, transactions


def warm_request(method, path, headers):
    if not path.startswith("/") or path.startswith("//"):
        raise ValueError("Invalid local cache request path")
    # Keep the default request inventory compatible with existing cache-generator
    # tests and logs, but submit actual daily work through the shared job manager.
    route = urlsplit(path)
    if route.path in ("/internal/cache/manual-review", "/charts/Transaction%20Logger"):
        params = parse_qs(route.query)
        days = params.get("start_date", [])
        ends = params.get("end_date", [])
        if len(days) == 1 and days == ends:
            kind = "manual-review" if route.path == "/internal/cache/manual-review" else "transactions"
            job_url = BASE_URL + "/reports/jobs/" + kind
            body = {"day": days[0], "form_code": params.get("form_code", ["fnb-consumer"])[0]}
            response = requests.request("POST", job_url, headers=headers, json=body,
                                        timeout=None, allow_redirects=False)
            while True:
                if not 200 <= response.status_code < 300:
                    raise RuntimeError("HTTP " + str(response.status_code))
                job = response.json()
                status = job.get("status")
                if status == "complete":
                    return ("report cached; SQL archive not saved"
                            if job.get("archive_saved") is False else "cached")
                if status not in ("queued", "running") or not re.fullmatch(r"[0-9a-f]{32}", str(job.get("id", ""))):
                    raise ValueError("Report job failed or returned incomplete data")
                time.sleep(2)
                response = requests.request("GET", job_url + "/" + job["id"], headers=headers,
                                            timeout=None, allow_redirects=False)
    response = requests.request(method, BASE_URL + path, headers=headers, timeout=None,
                                allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise RuntimeError("HTTP " + str(response.status_code))
    if "application/json" in response.headers.get("Content-Type", ""):
        payload = response.json()
        if isinstance(payload, dict) and (payload.get("error") or payload.get("incomplete")
                                          or payload.get("status") == "error"
                                          or payload.get("warmed") is False):
            raise ValueError("Report returned incomplete or failed data")
        if isinstance(payload, dict) and payload.get("archive_saved") is False:
            return "report cached; SQL archive not saved"
    elif path.startswith(("/internal/cache/manual-review", "/charts/Transaction%20Logger?")):
        raise ValueError("Expected JSON report response")
    return "cached"


def generate_cache(_unused=None):
    load_runtime_environment()
    secret = os.getenv("ALL_FILTERS_CHART_API_KEY")
    if not secret:
        raise RuntimeError("Cache generator API key is not configured.")
    headers = {"X-API-KEY": secret, "X-Usage-Source": "cache-generator"}
    update_metrics("cache_gen", f"started {datetime.now().isoformat()}")
    today = datetime.today().date()
    review, transactions = default_report_requests(today)
    try:
        with open("logged_chart_urls.txt", "r", encoding="utf-8") as handle:
            urls = sorted({strip_api_key_query(line.strip()) for line in handle if line.strip()})
    except FileNotFoundError:
        urls = []
    # Do not rewrite the live URL log: the API can append new entries concurrently.
    # Deduplicate the resolved defaults and old replay requests.
    known = set(review + transactions)
    # Legacy logged report paths may use literal spaces rather than %20.
    known_paths = {path.replace(" ", "%20") for _, path in known}
    remaining = []
    for url in urls:
        path = resolve_url_placeholders(url, today).replace(" ", "%20")
        # Historical report traffic must not expand the default seven-day warmup.
        if path.startswith(("/charts/Transaction%20Logger?", "/charts/Transaction%20Logger%20Recent%20Txns?",
                            "/reports/manual-review?", "/internal/cache/manual-review?")):
            continue
        if path not in known_paths:
            remaining.append(("GET", path))
            known_paths.add(path)
    total = len(review) + len(transactions) + len(remaining)
    completed = failed = 0
    update_metrics("cache_gen_error", f"Starting cache generation for {total} requests.")
    # Default business reports first; limit simultaneous calls to avoid flooding JM.
    for batch, workers in ((review, 3), (transactions, 3), (remaining, 1)):
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(warm_request, method, path, headers): path
                       for method, path in batch}
            for future in as_completed(futures):
                path = futures[future]
                completed += 1
                try:
                    status = future.result()
                    if status != "cached":
                        logging.getLogger(__name__).warning("%s: %s", path.split("?")[0], status)
                    if completed % 25 == 0 or completed == total:
                        update_metrics("cache_gen_error", f"Processed {completed}/{total}; {failed} failed.")
                except Exception as exc:
                    failed += 1
                    # Avoid recording query payloads, credentials or customer data.
                    logging.getLogger(__name__).warning("Cache warm failed (%s, %s)", path.split("?")[0], type(exc).__name__)
                    update_metrics("cache_gen_error", f"Processed {completed}/{total}; {failed} failed.")
    update_metrics("cache_gen", f"ended {datetime.now().isoformat()}")
    update_metrics("cache_gen_error", f"Cached {total - failed}/{total} requests; {failed} failed.")
    print(f"Cached {total - failed}/{total} requests; {failed} failed.")
    return failed


if __name__ == "__main__":
    if sys.argv[1:] == ["--verify-packaging"]:
        import chardet, charset_normalizer
        print("PACKAGING_CHECK_OK: cache_gen")
        raise SystemExit(0)
    load_runtime_environment()
    from runtime_logging import configure_logging
    configure_logging("cache_gen")
    raise SystemExit(1 if generate_cache() else 0)
