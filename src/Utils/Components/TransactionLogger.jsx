import React, { useState, useMemo, useEffect } from 'react';
import { readSavedTab, saveTab } from '../tabPreference';
import { InputText } from 'primereact/inputtext';
import { Dropdown } from 'primereact/dropdown';
import { Button } from 'primereact/button';
import '../../Styles/transactionLogger.css';
import ChartCard from './ChartCard';
import ReportLoadProgress from './ReportLoadProgress';
import ChartDataService from '../../Services/ChartDataService';
import { loggerDays, combineLoggerDays, fetchLoggerDays } from '../transactionLoggerDays';
import FNBDataTable from './FNBDataTable';
import ApplicationTimeline from './ApplicationTimeline';
import ManualReviewReport from '../../Components/ManualReviewReport';

const DailyTransactionResults = ({ startDate, endDate, formCode }) => {
    const days = useMemo(() => {
        try { return loggerDays(startDate, endDate); }
        catch { return null; }
    }, [startDate, endDate]);
    const [requestedDays, setRequestedDays] = useState(() => days || []);
    const [result, setResult] = useState(() => ({
        batches: new Map(), failures: new Set(), loading: Boolean(days?.length)
    }));

    useEffect(() => {
        if (!days || !requestedDays.length) return;
        const controller = new AbortController();
        setResult(previous => ({ ...previous, loading: true }));
        fetchLoggerDays(requestedDays, day => new ChartDataService('Transaction Logger', {
            start_date: day, end_date: day, form_code: formCode,
            include_transaction_ids: 'true', allow_partial: 'true', showComma: 'false',
        }).getChart({ throwOnError: true, signal: controller.signal }), (day, batch, error) => {
            setResult(previous => {
                const batches = new Map(previous.batches);
                const failures = new Set(previous.failures);
                if (error || batch.incomplete) failures.add(day);
                else failures.delete(day);
                if (batch && (!batch.incomplete || batch.rows.length || !batches.has(day))) {
                    batches.set(day, batch);
                }
                return { ...previous, batches, failures };
            });
        }, controller.signal).then(() => {
            if (!controller.signal.aborted) setResult(previous => ({ ...previous, loading: false }));
        });
        return () => controller.abort();
    }, [days, requestedDays, formCode]);

    const table = useMemo(() => combineLoggerDays(days || [], result.batches), [days, result.batches]);
    const complete = !result.loading && !result.failures.size && result.batches.size === days?.length;
    if (!days) return <p role="alert">Invalid date range.</p>;

    return <>
        <ReportLoadProgress loaded={[...result.batches.values()].filter(batch => !batch.incomplete).length} total={days.length}
            loading={result.loading} label="Loading transactions" />
        {!result.loading && result.failures.size > 0 && <div role="alert">
            Some dates could not be fully loaded. Available transactions are shown.
            <span> Dates to retry: {[...result.failures].sort().join(', ')}. </span>
            <Button type="button" label="Retry failed dates" icon="pi pi-refresh"
                onClick={() => {
                    setResult(previous => ({ ...previous, loading: true }));
                    setRequestedDays([...result.failures]);
                }} />
        </div>}
        {complete && <p role="status">Total transactions: {table.rows.length.toLocaleString()}</p>}
        {table.rows.length > 0 && <FNBDataTable data={table} styleNow={{ width: '100%' }}
            disableExport={!complete} exportName="Transaction Logger"
            rowDetails={row => <ApplicationTimeline trackingCode={row.tracking_code} />} />}
        {complete && table.rows.length === 0 && <p>No transactions found.</p>}
    </>;
};

function localDate(date) {
    return new Date(date.getTime() - date.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

const TransactionLogger = ({ requestedTransactions = [] }) => {
    const [dateRange, setDateRange] = useState(() => {
        const today = new Date();
        const start = new Date(today);
        start.setDate(start.getDate() - 6);
        return { start: localDate(start), end: localDate(today) };
    });
    const [draftDates, setDraftDates] = useState(dateRange);
    const [view, setView] = useState(() => (requestedTransactions || []).length
        ? 'transactions'
        : readSavedTab('reporting-dashboard.transaction-logger.active-tab', ['transactions', 'manual-review'], 'manual-review'));
    useEffect(() => {
        saveTab('reporting-dashboard.transaction-logger.active-tab', view);
    }, [view]);
    const [requestedTxnInput, setRequestedTxnInput] = useState(
        (requestedTransactions || []).join(', ')
    );

    const [requestedTransactionFilter, setRequestedTransactionFilter] =
        useState(requestedTransactions || []);

    const [selectedFormCode, setSelectedFormCode] =
        useState('fnb-consumer');

    const formCodeOptions = useMemo(
        () => [
            
            { "label": "FNB Business Dev", "value": "fnb-biz-dev" },
            { "label": "FNB Business Dev Receipt", "value": "fnb-biz-dev-receipt" },
            { "label": "FNB Business Review", "value": "sb-review" },
            { "label": "FNB Consumer Loans", "value": "fnb-consumer" },
            { "label": "FNB Consumer Loans Receipt", "value": "fnb-consumer-receipt" },
            { "label": "FNB Consumer Review", "value": "fnb-consumer-review" },
            { "label": "FNB Consumer Review Receipt", "value": "fnb-consumer-rev-rcp" },
            { "label": "FNB Consumer Review Receipt 2", "value": "fnb-consumer-rev-rc" },
            { "label": "FNB Small Business Receipt", "value": "fnb-sb-receipt" },
            { "label": "FNB Support", "value": "fnbsupport" },
            { "label": "FNB Warehouse", "value": "fnb-warehouse" },
            { "label": "FNB Dashboard", "value": "fnb-dashboard" },
            { "label": "FNB Workspaces", "value": "workspaces" },
            { "label": "Small Business CoApplicant", "value": "sb-coapplicant" },
            { "label": "Small Business Post Approval", "value": "sb-postapproval" },
            { "label": "Small Business Primary", "value": "sb-primary" }


        ],
        []
    );

    const { start: startDate, end: endDate } = dateRange;
    const exactSearch = requestedTransactionFilter.length > 0;
    const tableParams = exactSearch
        ? { tracking_codes: requestedTransactionFilter.join(',') }
        : { start_date: startDate, end_date: endDate, form_code: selectedFormCode };

    function loadTransactions(event) {
        event.preventDefault();
        const codes = [...new Set(requestedTxnInput.split(',').map(code => code.trim()).filter(Boolean))];
        if (!codes.length) setDateRange(draftDates);
        setRequestedTransactionFilter(codes);
    }

    function openApplication(code) {
        setRequestedTxnInput(code);
        setRequestedTransactionFilter([code]);
        setView('transactions');
    }

    return (
        <div className="transaction-logger">
            <nav className="transaction-logger__filters" aria-label="Transaction Logger views">
                <Button type="button" label="Transactions" icon="pi pi-search"
                    outlined={view !== 'transactions'} aria-pressed={view === 'transactions'}
                    onClick={() => setView('transactions')} />
                <Button type="button" label="Manual Review Report" icon="pi pi-table"
                    outlined={view !== 'manual-review'} aria-pressed={view === 'manual-review'}
                    onClick={() => setView('manual-review')} />
            </nav>
            {view === 'manual-review' ? (
                <ManualReviewReport onApplicationSelect={openApplication} />
            ) : (
        <ChartCard title="Transaction Logger" styleNow={{ width: '100%' }} noDialog
            items={
                <div className="transaction-logger">
                    <form className="transaction-logger__filters" onSubmit={loadTransactions}>
                        <label htmlFor="logger-tracking-codes">
                            Transaction IDs
                            <InputText id="logger-tracking-codes" value={requestedTxnInput}
                                onChange={event => setRequestedTxnInput(event.target.value)}
                                placeholder="Tracking codes (comma-separated)" />
                        </label>
                        <label htmlFor="logger-form">
                            Journey Manager form
                            <Dropdown inputId="logger-form" value={selectedFormCode}
                                options={formCodeOptions} onChange={event => {
                                    setSelectedFormCode(event.value);
                                }} disabled={exactSearch || Boolean(requestedTxnInput.trim())} />
                        </label>
                        <label>Created from
                            <input type="date" required value={draftDates.start} max={draftDates.end}
                                disabled={Boolean(requestedTxnInput.trim())}
                                onChange={event => setDraftDates(previous => ({ ...previous, start: event.target.value }))} />
                        </label>
                        <label>Created through
                            <input type="date" required value={draftDates.end} min={draftDates.start}
                                disabled={Boolean(requestedTxnInput.trim())}
                                onChange={event => setDraftDates(previous => ({ ...previous, end: event.target.value }))} />
                        </label>
                        <Button type="submit" label="Load transactions" icon="pi pi-search" />
                    </form>
                    <section className="transaction-logger__results" aria-labelledby="logger-results-title">
                        <h2 id="logger-results-title">
                            {requestedTransactionFilter.length ? 'Transaction search results' : 'Recent transactions'}
                        </h2>
                        <p>{exactSearch ? "All forms and available dates" : startDate + " through " + endDate}</p>
                        {exactSearch ? <FNBDataTable key={JSON.stringify(tableParams)} data="Transaction Logger"
                            extraParams={tableParams} styleNow={{ width: '100%' }}
                            rowDetails={row => <ApplicationTimeline trackingCode={row.tracking_code} />} />
                            : <DailyTransactionResults key={JSON.stringify(tableParams)}
                                startDate={startDate} endDate={endDate} formCode={selectedFormCode} />}
                    </section>
                </div>
            }
        />
            )}
        </div>
    );
};

export default TransactionLogger;
