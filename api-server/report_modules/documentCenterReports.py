from DB import SQLConn, Transaction
from dateutil.relativedelta import relativedelta
from datetime import datetime
from contextlib import contextmanager
from report_modules.condition_utils import get_date_filter
from utils import try_int, get_header, get_list_of_months_between


def _count_value(result, key="data"):
    if isinstance(result, list):
        if not result:
            return 0
        result = result[0]
    if isinstance(result, dict):
        result = result.get(key, 0)
    return try_int(result) or 0

@contextmanager
def document_center_transaction():
    sql = SQLConn(kind="CustomerDocumentCenter")
    try:
        sql.connect()
        if sql.connection is None:
            raise ConnectionError("Customer Document Center database unavailable")
        yield Transaction(sql)
    finally:
        sql.disconnect()


def _validated_date(value):
    if not isinstance(value, str):
        raise ValueError("Document Center date range is required")
    return datetime.strptime(value, "%Y-%m-%d").date().isoformat()


def get_document_center_insights(params):
    left_start = _validated_date(params.get("start_date_for_left_graph"))
    left_end = _validated_date(params.get("end_date_for_left_graph"))
    right_start = _validated_date(params.get("start_date_for_right_graph"))
    right_end = _validated_date(params.get("end_date_for_right_graph"))
    left_year, right_year = left_start[:4], right_start[:4]
    with document_center_transaction() as txn:
        rows = [
            [f"Total number of documents uploaded <b>({left_year})</b>", count_of_docs(left_start, left_end, txn)],
            [f"Total number of applications/users that resulted in at least 1 upload <b>({left_year})</b>", count_of_users(left_start, left_end, txn)],
            [f"Total number of documents uploaded <b>({right_year})</b>", count_of_docs(right_start, right_end, txn)],
            [f"Total number of applications/users that resulted in at least 1 upload <b>({right_year})</b>", count_of_users(right_start, right_end, txn)],
        ]
    return {"headers": ["Yearly Doc Center Upload Stats", "Count"], "rows": rows}


def count_of_users(start_date, end_date, txn=None):
    start_date, end_date = _validated_date(start_date), _validated_date(end_date)
    if txn is None:
        with document_center_transaction() as txn:
            return count_of_users(start_date, end_date, txn)
    return txn.get_transactions_by_sql_query(f'''SELECT COUNT(DISTINCT combined.UserId) AS data
        FROM (
            SELECT app.UserId
            FROM [CustomerDocumentCenter].[dbo].[Applications] app
            UNION
            SELECT ap.UserId
            FROM [CustomerDocumentCenter].[dbo].[Applicants] ap
        ) AS combined
        INNER JOIN [CustomerDocumentCenter].[dbo].[DocumentCenter] dc
            ON dc.UserId = combined.UserId
        WHERE 
        {get_date_filter(start_date,end_date,"dc.CreatedDate")}
        ;''')


def count_of_docs(start_date, end_date, txn=None):
    start_date, end_date = _validated_date(start_date), _validated_date(end_date)
    if txn is None:
        with document_center_transaction() as txn:
            return count_of_docs(start_date, end_date, txn)
    return txn.get_transactions_by_sql_query(f'''SELECT COUNT(DISTINCT dc.CreatedDate) AS data
        FROM (
            SELECT app.UserId
            FROM [CustomerDocumentCenter].[dbo].[Applications] app
            UNION
            SELECT ap.UserId
            FROM [CustomerDocumentCenter].[dbo].[Applicants] ap
        ) AS combined
        INNER JOIN [CustomerDocumentCenter].[dbo].[DocumentCenter] dc
            ON dc.UserId = combined.UserId
        WHERE {get_date_filter(start_date,end_date,"dc.CreatedDate")};''')



def get_document_center_monthly_insights(start_date, end_date, include_categories=True):
    intervals = get_list_of_months_between(start_date, end_date)
    headers = ["-"]
    rows = [
        ["Number Of Users"],
        ["Number of Documents"],
        ["Consumer"],
        ["Business"],
        ["Banker"]

    ]
    if not intervals:
        return {"rows": rows, "headers": headers}
    with document_center_transaction() as txn:
        for interval in intervals:
            resp = txn.get_transactions_by_sql_query(f'''
            SELECT COUNT(DISTINCT dc.CreatedDate) AS noofdocs, Count(DISTINCT(dc.UserId)) as numofusers
            FROM (
                SELECT app.UserId
                FROM [CustomerDocumentCenter].[dbo].[Applications] app
                UNION
                SELECT ap.UserId
                FROM [CustomerDocumentCenter].[dbo].[Applicants] ap
            ) AS combined
            INNER JOIN [CustomerDocumentCenter].[dbo].[DocumentCenter] dc
                ON dc.UserId = combined.UserId
            WHERE  {in_between_sql_condition(interval)}''')
            corBorB = ["Consumer", "Business", "Banker"]
            resp2 = []
            for category in corBorB if include_categories else ():
                val = txn.get_transactions_by_sql_query(f'''
                    Select Count(*) as data from [CustomerDocumentCenter].[dbo].[ApplicantXProduct] as prod
                    join [CustomerDocumentCenter].[dbo].[ApplicationDocuments] as appdoc on prod.ApplicantXProductId = appdoc.ApplicantXProductId
                    join [CustomerDocumentCenter].[dbo].[DocumentCenter] as dc on appdoc.ApplicationDocumentID = dc.ApplicationDocumentID
                    where prod.Product = '{category}'
                    and {in_between_sql_condition(interval)}  ''')
                resp2.append(_count_value(val))

            monthly_counts = resp[0] if isinstance(resp, list) and resp else {}
            rows[0].append(_count_value(monthly_counts, "numofusers"))
            rows[1].append(_count_value(monthly_counts, "noofdocs"))
            if include_categories:
                rows[2].append(resp2[0])
                rows[3].append(resp2[1])
                rows[4].append(resp2[2])

            headers.append(get_header(interval).get("label", "0"))

    return {
        "rows": rows, "headers": headers
    }


def get_document_center_monthly_insights_line(start_date, end_date):
    resp = get_document_center_monthly_insights(start_date, end_date, include_categories=False)
    return {
            "labels": [item for item in resp["headers"] if item != "-"],
            "list": [
                {
                    "name": "Documents",
                    "type": "bar",
                    "data": resp["rows"][1][1:]
                },
                {
                    "name": "Users",
                    "type": "line",
                    "data": resp["rows"][0][1:]
                }
        ]
        }



# Created date - filter
# UserId - as key 
# get me monthly analysis table 




    

def in_between_sql_condition(interval):
    return f" dc.CreatedDate >= '{interval['start_date']}' AND dc.CreatedDate <= '{interval['end_date']}'"



