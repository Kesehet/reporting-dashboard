from datetime import datetime
import json
import os
from typing import Any, Dict, List, Optional
from cache_manager import get_cached_item, set_cached_item, clear_all_cache,  cached_date_list
from utils import *
import json
import os
import time
from typing import Any, Dict, Optional
import hashlib
import logging
import tempfile
import requests
from requests.auth import HTTPBasicAuth
from config import get_env_value
from jm_endpoints import jm_fluent_base_url

logger = logging.getLogger(__name__)


class FluentAPIBase:
    """Small reusable client for TJM Fluent API REST endpoints."""

    def __init__(
        self,
        base_url: str,
        username: Optional[str] = None,
        password: Optional[str] = None,
        timeout: int = 600,
    ) -> None:
        self.base_url = jm_fluent_base_url(base_url)
        self.username = username or os.getenv("TJM_USERNAME") or os.getenv("FLUENT_API_USERNAME")
        self.password = password or os.getenv("TJM_PASSWORD") or os.getenv("FLUENT_API_PASSWORD")
        
        self.timeout = timeout
        self.deadline = None
        
        self.session = requests.Session()
        self.session.auth = HTTPBasicAuth(self.username, self.password)
        self._auth_retry_count = 0



    def make_request(self, url, data, retries=3, delay=2, debug = False, method="POST", is_fluent_api=True, use_cache=True):
        
        url = self.base_url + url
        if not is_fluent_api:
            url = url.replace("/fluentapi","")

        cache_dir = "jm_cache"     
        if use_cache:
            os.makedirs(cache_dir, exist_ok=True)
        
        cache_key = json.dumps([method, url, self.username, data], sort_keys=True)
        filepath = os.path.join(cache_dir, hashlib.sha256(cache_key.encode("utf-8")).hexdigest() + ".json")

        is_txn_list = url.endswith("/txnquery/listValues")
        is_list_query = is_txn_list or url.endswith("/jobquery/listValues")
        is_detail_query = url.endswith("/txnquery/firstValue") or "/transactions/v1/" in url

        def cacheable(value):
            # Reject error objects and malformed list entries, including old cache files.
            if is_list_query:
                return isinstance(value, list) and (not is_txn_list or all(
                    isinstance(item, dict) and item.get("id") for item in value
                ))
            if is_detail_query and not isinstance(value, dict):
                return False
            if url.endswith("/txnquery/firstValue") and not isinstance(value.get("propertyMap", {}), dict):
                return False
            return value is not None and not (isinstance(value, dict) and
                (value.get("error") or value.get("status") == "error"))

        if use_cache and os.path.exists(filepath):
            try:
                with open(filepath, "r", encoding="utf-8") as f:
                    cached = json.load(f)
                if cacheable(cached):
                    if debug:
                        print(f"Loading cached response: {filepath}")
                    return cached
            except (OSError, ValueError):
                pass
        elif debug:
            print(f"{filepath}")

        for attempt in range(retries):
            remaining = self.deadline - time.monotonic() if self.deadline is not None else None
            if remaining is not None and remaining <= 0:
                return {"error": "Journey Manager day time budget exhausted"}
            timeout = self.timeout if remaining is None else (min(5, remaining), min(20, remaining))
            try:
                
                if method == "POST":
                    response = self.session.post(url, json=data, timeout=timeout)
                if method == "GET":
                    response = self.session.get(url, json=data, timeout=timeout)
                    
                response.raise_for_status()
                r = response.text
                if debug:
                    print("Response from Server", r)

                r = json.loads(r)
                if (is_list_query or is_detail_query) and not cacheable(r):
                    raise ValueError("Journey Manager returned an invalid response")

                if use_cache and cacheable(r):
                    # Daily requests may share transaction-detail cache entries.
                    # Publish a complete JSON file atomically, never a partial write.
                    temp_path = None
                    try:
                        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                dir=cache_dir, prefix=".jm-cache-", delete=False) as f:
                            temp_path = f.name
                            json.dump(r, f, indent=2)
                        os.replace(temp_path, filepath)
                        temp_path = None
                    except OSError:
                        # A cache write failure must not discard a successful JM response.
                        pass
                    finally:
                        if temp_path:
                            try:
                                os.unlink(temp_path)
                            except OSError:
                                pass
                
                return r
                
            except Exception as e:
                status = e.response.status_code if isinstance(e, requests.HTTPError) and e.response is not None else None
                permanent = status is not None and 400 <= status < 500 and status not in (408, 429)
                # Log only diagnostic metadata, never credentials or transaction payloads.
                logger.warning("JM request failed (endpoint=%s, status=%s, attempt=%s/%s, reason=%s)",
                               url.rsplit("/", 1)[-1], status, attempt + 1, retries, type(e).__name__)
                if not permanent and attempt < retries - 1:
                    pause = min(delay * (2 ** attempt), 10)
                    if self.deadline is not None:
                        pause = min(pause, max(0, self.deadline - time.monotonic()))
                    time.sleep(pause)
                else:
                    return {"error": "Journey Manager request failed", "http_status": status}

    

class TransactionSearchError(RuntimeError):
    pass


class FluentAPITransactionSearch:
    def __init__(self, client: Optional[FluentAPIBase] = None) -> None:
        self.client = client or FluentAPIBase(
            base_url=jm_fluent_base_url(),
            username=get_env_value("REACT_APP_JOURNEY_MANAGER_USER") or os.getenv("REACT_APP_JOURNEY_MANAGER_USER"),
            password=get_env_value("REACT_APP_JOURNEY_MANAGER_PASSWORD") or os.getenv("REACT_APP_JOURNEY_MANAGER_PASSWORD"),
        )

    def search_txn(self, 
                   tracking_code: str, 
                   start_date: str, 
                   end_date: str,
                   form_code: str,
                   just_tracking_code: bool,
                   full_response: bool,
                   include_transaction_ids: bool = False,
                   incomplete_reasons=None
                   ) -> Dict[str, Any]:
            
        partial = incomplete_reasons is not None
        if partial and isinstance(self.client, FluentAPIBase):
            self.client.deadline = time.monotonic() + 100
        all_possible_results = []
        tracking_codes = {}
        seen_ids = set()
        # Exact tracking codes are independent of form, status and date filters.
        # Do not even construct date intervals for this search.
        intervals = [None] if tracking_code else get_list_of_days_between(start_date, end_date)
        for interval in intervals:
            base_payload = {"withFormXml": "false" if just_tracking_code else "true"}
            if tracking_code:
                base_payload["setTrackingCode"] = tracking_code
                base_payload["setFetchLimit"] = "1"
            else:
                def parse_date(value):
                    if isinstance(value, datetime):
                        return value
                    return datetime.strptime(value, "%Y-%m-%d") if value else datetime.now()

                start_dt = parse_date(interval["start_date"])
                end_dt = parse_date(interval["end_date"])
                startDate = start_dt.replace(hour=0, minute=0, second=0, microsecond=0)
                endDate = end_dt.replace(hour=23, minute=59, second=59, microsecond=0)
                base_payload.update({
                    "setStartDate": startDate.isoformat().split(".")[0] + " MDT",
                    "setEndDate": endDate.isoformat().split(".")[0] + " MDT",
                    "setFormCode": form_code,
                    "setFetchLimit": "100",
                    "hasProperty": "Fatal Error",
                })
            request_options = {"use_cache": False} if tracking_code else {}

            direct_payloads = self.client.make_request(
                '/txnquery/listValues', data=base_payload, retries=3, delay=2, **request_options
                )

            payloads = [direct_payloads]
            query_names = ["exact" if tracking_code else "fatal-error"]

            if not tracking_code:
                for status in ("Abandoned", "Saved"):
                    query_names.append(status)
                    payloads.append(self.client.make_request(
                        "/txnquery/listValues",
                        data={
                            "setStartDate": base_payload["setStartDate"],
                            "setEndDate": base_payload["setEndDate"],
                            "withFormXml": base_payload["withFormXml"],
                            "setFormStatus": status,
                            "setFormCode": form_code,
                        },
                        retries=3,
                        delay=2,
                    ))

            valid_payloads = []
            for name, payload in zip(query_names, payloads):
                if not isinstance(payload, list):
                    if not partial:
                        raise TransactionSearchError("Journey Manager did not return a transaction list")
                    incomplete_reasons.add("transaction lists")
                    logger.warning("Transaction Logger incomplete list (date=%s, query=%s)", interval["start_date"], name)
                else:
                    valid_payloads.append(payload)
            payloads = valid_payloads

            all_transactions = []
            for payload in payloads:
                for txn in payload:
                    if not isinstance(txn, dict):
                        if partial:
                            incomplete_reasons.add("transaction lists")
                            continue
                        raise TransactionSearchError("Journey Manager returned an invalid transaction")
                    if tracking_code and str(txn.get("trackingCode", "")).upper() != tracking_code.upper():
                        continue
                    txn_id = txn.get("id")
                    if not txn_id:
                        if partial:
                            incomplete_reasons.add("transaction lists")
                            continue
                        raise TransactionSearchError("Transaction payload did not include an id")
                    if txn_id in seen_ids:
                        continue
                    seen_ids.add(txn_id)
                    all_transactions.append(txn)

            for txn in all_transactions:
                if just_tracking_code:
                    code = txn.get("trackingCode")
                    if code:
                        tracking_codes[code] = None
                    continue
                txn_id = txn["id"]

                result: Dict[str, Any] = {
                    "transaction": txn,
                    "properties": {},
                }

                
                property_response = self.client.make_request(
                    '/txnquery/firstValue', 
                    data = {"setId": str(txn_id), "withPropertyMap": True}, retries=3 if partial else 1, delay=2, **request_options)
                
                properties_failed = (not isinstance(property_response, dict) or property_response.get("error") or property_response.get("status") == "error" or not isinstance(property_response.get("propertyMap", {}), dict))
                if properties_failed and include_transaction_ids:
                    if not partial:
                        raise TransactionSearchError("Journey Manager transaction properties could not be loaded")
                    incomplete_reasons.add("transaction properties")
                    property_response = {}
                result["properties"] = property_response.get("propertyMap",{})

                result["isBankerAssisted"] = result.get("properties",{}).get("isBankerAssisted", "")
                result["Start Date"] = result.get("transaction",{}).get("timeCreated", "")
                form_info = result.get("properties",{}).get("FormInfoMap", "{}")
                try:
                    form_info = json.loads(form_info) if isinstance(form_info, str) else form_info
                    result["Associated Tracking Codes"] = ", ".join(form_info.keys()) if isinstance(form_info, dict) else ""
                except (ValueError, TypeError):
                    result["Associated Tracking Codes"] = ""
                    if partial:
                        incomplete_reasons.add("transaction properties")
                result["Form Name"] = result.get("transaction",{}).get("formName", "")


                form_xml = result.get("transaction", {}).get("formXml") or ""
    
                result["CurrentPage"] = (
                    form_xml.split("CurrentPage>", 1)[1].split("</CurrentPage", 1)[0].replace("</", "")
                    if "CurrentPage>" in form_xml and "</CurrentPage" in form_xml
                    else None
                )



                is_error = False
                error_now = ""
                # Find any key that starts or contains the word Error
                for p in result["properties"].keys():
                    if "fatal error" in str(p).lower():
                        error_now = result["properties"].get(str(p))
                        print(f"{p}: Contains Error ! \n {error_now}")
                        print("-------------------------")
                        is_error = True
                        break
                
                result["is_error"] = None if properties_failed else is_error
                result['error'] = None if properties_failed else error_now
                result["tracking_code"] = result.get("transaction",{}).get("trackingCode", "Missing tracking code")

                

                result["aa_call"] = self.client.make_request(
                        f'/transactions/v1/{txn_id}', method="GET", retries=3 if partial else 1, delay=2, data={}, debug=False, is_fluent_api=False, **request_options
                    )
                
                if include_transaction_ids and (not isinstance(result["aa_call"], dict) or result["aa_call"].get("error") or result["aa_call"].get("status") == "error"):
                    if not partial:
                        raise TransactionSearchError("Journey Manager transaction details could not be loaded")
                    incomplete_reasons.add("transaction details")
                    result["aa_call"] = {}
                result["submissionGroupNames"] = result["aa_call"].get("submissionGroupNames", "")
                result["Form Status"] = result.get("transaction",{}).get("formStatus", "Missing Form Status")
                
                if full_response:
                    job_payload = {
                        "addOrderByAsc": "timeLastProcessed",
                        "setReferenceNumber": tracking_code,
                        "setFetchLimit": "1",
                    }
                    job_response = self.client.make_request(
                            '/jobquery/listValues',
                            data =job_payload, retries=1, delay=2, **request_options)
                    result["job_query"] = job_response
                        
                
                if not full_response:
                    del result["properties"]
                    del result["transaction"]
                    del result["aa_call"]

                
                if include_transaction_ids:
                    result['_transaction_id'] = str(txn_id)
                all_possible_results.append(result)
            if tracking_code and all_transactions:
                break
        if just_tracking_code:
            return list(tracking_codes)
        
        return all_possible_results


def search_txn(params: Dict, start_date: str, end_date: str, just_tracking_code:bool) -> Dict[str, Any]:
    searcher = FluentAPITransactionSearch()
    tracking_codes = list(dict.fromkeys(code.strip() for code in str(params.get("tracking_codes") or "").split(",") if code.strip())) or [""]
    form_code = params.get("form_code", "fnb-consumer")
    full_response = params.get("full_response", False)
    include_ids = (not just_tracking_code and not any(tracking_codes)
                   and str(params.get('include_transaction_ids', '')).lower() == 'true')
    partial = include_ids and start_date == end_date and str(params.get("allow_partial", "")).lower() == "true"
    incomplete_reasons = set() if partial else None
    result = []
    for tracking_code in tracking_codes:
        result.append(
            searcher.search_txn(tracking_code, start_date, end_date, form_code, just_tracking_code, full_response,
                                **({'include_transaction_ids': True} if include_ids else {}),
                                **({'incomplete_reasons': incomplete_reasons} if partial else {}))
        )
        # with open(f".cache_requests/{tracking_code}_cached.json", "w") as f:
        #     f.write(json.dumps(searcher.search_txn(tracking_code, start_date, end_date, form_code, just_tracking_code, full_response=True), indent=4))
    
    if just_tracking_code:
        return result
    
    final_result = []
    for r in result:
        for s in r:
            final_result.append(s)
    if len(final_result) == 0:
        if incomplete_reasons:
            return {"headers": [], "rows": [], "row_ids": [], "incomplete": True}
        return {
            "headers" : ["-"],
            "rows" : [["No txns found"]]
        }
    row_ids = [item.pop("_transaction_id") for item in final_result] if include_ids else None
    response = {
        "headers": list(final_result[0].keys()),
        "rows": [list(item.values()) for item in final_result]
    }
    if include_ids:
        response["row_ids"] = row_ids
    if incomplete_reasons:
        logger.warning("Transaction Logger incomplete day (date=%s, failed=%s)", start_date, ", ".join(sorted(incomplete_reasons)))
        response["incomplete"] = True
    return response
    



    
