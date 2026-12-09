import React, { useEffect, useMemo, useState } from 'react';
import { DataTable } from 'primereact/datatable';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import '../Styles/manualReviewReport.css';
import { Column } from 'primereact/column';
import { fetchReportDay } from '../Services/reportJobService';
import ReportLoadProgress from '../Utils/Components/ReportLoadProgress';
import { loggerDays, fetchDayBatches } from '../Utils/transactionLoggerDays';
import { combineManualReviewDays, validateManualReviewBatch, manualReviewCoverage } from '../Utils/manualReviewDays';

function localDate(date) {
    const local = new Date(date.getTime() - date.getTimezoneOffset() * 60000);
    return local.toISOString().slice(0, 10);
}

function duration(row) {
    if (row.duration_seconds == null) return 'Unavailable';
    const minutes = Math.floor(row.duration_seconds / 60);
    const elapsed = minutes === 0 ? '<1 min' : [
        Math.floor(minutes / 60) ? `${Math.floor(minutes / 60)} hr` : '',
        `${minutes % 60} min`,
    ].filter(Boolean).join(' ');
    return row.in_review ? `${elapsed} (${row.archived ? 'at last snapshot' : 'ongoing'})` : elapsed;
}

function csvCell(value) {
    if (typeof value === 'number') return String(value);
    let text = String(value ?? '');
    // Prevent formula execution when external text is opened in Excel.
    if (/^[\s\uFEFF]*[=+\-@]|^[\t\r\n]/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
}

function downloadCsv(records, filename) {
    const csv = '\uFEFF' + records.map(record =>
        Array.from({ length: 9 }, (_, index) => csvCell(record[index])).join(',')
    ).join('\r\n') + '\r\n';
    const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8;' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function ManualReviewReport({ onApplicationSelect } = {}) {
    const [end, setEnd] = useState(() => localDate(new Date()));
    const [start, setStart] = useState(() => {
        const date = new Date();
        date.setDate(date.getDate() - 6);
        return localDate(date);
    });
    const [query, setQuery] = useState(null);
    const [batches, setBatches] = useState(() => new Map());
    const [failedDays, setFailedDays] = useState(() => new Map());
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [type, setType] = useState('');
    const [channel, setChannel] = useState('');
    const [completion, setCompletion] = useState('');

    useEffect(() => {
        if (!query) return undefined;
        const controller = new AbortController();
        const fetchDay = async day => {
            const batch = await fetchReportDay('manual-review', day, { signal: controller.signal });
            if ((batch.created_from && batch.created_from !== day) ||
                (batch.created_through && batch.created_through !== day)) {
                throw new Error('Report response does not match the requested date.');
            }
            return batch;
        };
        fetchDayBatches(query.pending, fetchDay, (day, batch, failure) => {
            setFailedDays(previous => {
                const next = new Map(previous);
                if (failure || batch.incomplete) next.set(day, failure?.message || 'Incomplete date');
                else next.delete(day);
                return next;
            });
            if (failure) {
                console.warn('Manual Review date could not be loaded:', day, failure.message);
            } else {
                if (batch.archive_saved === false) console.warn('Manual Review archive write failed:', day);
                if (batch.archive_saved == null && batch.rows.some(row => !row.archived)) {
                    console.warn('Manual Review archive write not confirmed:', day);
                }
                setBatches(previous => {
                    const existing = previous.get(day);
                    if (batch.incomplete && existing && !batch.rows.length && existing.rows.length) return previous;
                    return new Map(previous).set(day, batch);
                });
                if (batch.incomplete) console.warn('Manual Review incomplete date:', day);
            }
        }, controller.signal, 7, validateManualReviewBatch).then(() => {
            if (!controller.signal.aborted) setLoading(false);
        });
        return () => controller.abort();
    }, [query]);

    const rows = useMemo(() => query ? combineManualReviewDays(query.days, batches) : null, [query, batches]);
    const complete = Boolean(query && !loading && !failedDays.size && batches.size === query.days.length);

    const coverage = manualReviewCoverage(query?.days || [], batches);
    const filtered = (rows || []).filter(row =>
        (!type || row.application_type === type) && (!channel || row.channel === channel));
    const completed = filtered.filter(row => row.completed).length;

    const incomplete = filtered.length - completed;
    const displayed = filtered.filter(row => !completion ||
        (completion === 'completed' ? row.completed : !row.completed));

    function exportReport() {
        if (!complete || !rows) return;
        const records = [
            ['Manual Review Report'],
            ['Created from', query.start],
            ['Created through', query.end],
            ...(coverage.historical ? [['Historical coverage', 'Available archived records only; completeness not verified'],
                ['Dates without saved job history', coverage.noHistory.join(', ')]] : []),
            ['Application type', type || 'All'],
            ['Channel', channel || 'All'],
            ['Application completion (details only)', completion === 'completed'
                ? 'Completed' : completion === 'incomplete' ? 'Not completed' : 'All'],
            [],
            ['Review summary', 'Count'],
            ['Sent to Manual Review', filtered.length],
            ['Completed after Manual Review', completed],
            ['Not completed after Manual Review', incomplete],
            ['Application rows exported', displayed.length],
            [],
            ['Application ID', 'Application type', 'Channel', 'Source', 'Outcome', 'Reviewer',
                'Time in Manual Review', 'Application completion', 'Manual Review notes'],
            ...displayed.map(row => [
                row.application_id, row.application_type, row.channel,
                row.archived ? 'Archived Workspace' : 'Live Journey Manager',
                row.outcome || (row.in_review ? 'Pending review' : 'Unavailable'),
                row.reviewer || 'Unavailable',
                duration(row),
                row.completed ? 'Completed' : row.in_review ? 'Not completed (in review)' : 'Not completed',
                (row.notes || []).join('\n'),
            ]),
        ];
        downloadCsv(records, `Manual_Review_Report_${query.start}_to_${query.end}.csv`);
    }

    function changeDate(setter, value) {
        setter(value);
        // Never leave results for the previous query under newly edited dates.
        setQuery(null);
        setBatches(new Map());
        setFailedDays(new Map());
        setLoading(false);
        setError('');
    }

    function run(event) {
        event.preventDefault();
        let days;
        try {
            if ((Date.parse(end) - Date.parse(start)) / 86400000 > 30) throw new Error('Select an application creation date range of 1 to 31 days.');
            days = loggerDays(start, end);
        } catch (failure) {
            setError(failure.message);
            return;
        }
        setBatches(new Map());
        setFailedDays(new Map());
        setError('');
        setLoading(true);
        setQuery({ start, end, days, pending: days });
    }

    return (
        <section className="w3-container manual-review" aria-labelledby="manual-review-title">
            <header className="manual-review__panel">
                <h1 id="manual-review-title">Manual Review Report</h1>

                <form onSubmit={run} className="manual-review__controls">
                    <label>Created from <input type="date" required value={start} max={end}
                        onChange={event => changeDate(setStart, event.target.value)} /></label>
                    <label>Created through <input type="date" required value={end} min={start}
                        onChange={event => changeDate(setEnd, event.target.value)} /></label>
                    <Button type="submit" label="Run report" icon="pi pi-search" loading={loading} />
                    <Button type="button" label="Export CSV" icon="pi pi-download"
                        onClick={exportReport} disabled={!complete} />
                </form>
            </header>

            {error && <div className="manual-review__message" role="alert">{error}</div>}
            {query && <ReportLoadProgress loaded={[...batches.values()].filter(batch => !batch.incomplete).length} total={query.days.length}
                loading={loading} label="Loading applications" />}
            {!loading && failedDays.size > 0 && <div className="manual-review__message" role="alert">
                Some dates could not be fully loaded. Available applications are shown.
                <Button type="button" label="Retry failed dates" icon="pi pi-refresh" onClick={() => {
                    const pending = [...failedDays.keys()];
                    if (!pending.length) return;
                    console.info('Manual Review retrying dates:', pending);
                    setLoading(true);
                    setQuery(previous => ({ ...previous, pending }));
                }} />
            </div>}

            {rows && <>
                <div className="manual-review__message">Report dates: {query.start} through {query.end} ({query.days.length} days)</div>
                {coverage.historical > 0 && <div className="manual-review__message" role="status">
                    Historical results include available saved records only. Full historical coverage cannot be verified.
                    {coverage.noHistory.length > 0 && ` No saved job history for ${coverage.noHistory.length} selected dates.`}
                    {complete && " Counts and CSV reflect available records."}
                </div>}

                <section className="manual-review__panel">
                    <h2>Review summary</h2>

                    <div className="manual-review__controls">
                        <label>Application type <select value={type} onChange={event => setType(event.target.value)}>
                            <option value="">All</option><option>Business</option><option>Consumer</option>
                        </select></label>
                        <label>Channel <select value={channel} onChange={event => setChannel(event.target.value)}>
                            <option value="">All</option><option>In-Branch</option><option>Online</option><option>Unknown</option>
                        </select></label>
                        <label>Application completion <select value={completion} onChange={event => setCompletion(event.target.value)}>
                            <option value="">All</option><option value="completed">Completed</option>
                            <option value="incomplete">Not completed</option>
                        </select></label>
                    </div>

                    <dl className="manual-review__metrics" aria-live="polite">
                        <div><dt>Sent to Manual Review</dt><dd>{complete ? filtered.length : "..."}</dd></div>
                        <div><dt>Completed after Manual Review</dt><dd>{complete ? completed : "..."}</dd></div>
                        <div><dt>Not completed after Manual Review</dt><dd>{complete ? incomplete : "..."}</dd></div>
                    </dl>
                </section>
                <section className="manual-review__panel">
                    <h2>Applications</h2>
                    {(rows.length > 0 || complete) && <DataTable size="small" stripedRows value={displayed} dataKey="application_id" paginator rows={25} scrollable
                        emptyMessage={complete ? "No applications match these filters." : "No matching applications loaded yet."}>
                        <Column field="application_id" header="Application ID" sortable
                            body={row => onApplicationSelect ? (
                                <Button type="button" link label={row.application_id}
                                    onClick={() => onApplicationSelect(row.application_id)} />
                            ) : row.application_id} />
                        <Column field="application_type" header="Application type" sortable />
                        <Column field="channel" header="Channel" sortable />
                        <Column field="archived" header="Source" body={row => row.archived ? 'Archived Workspace' : 'Live Journey Manager'} />
                        <Column field="outcome" header="Outcome" body={row => row.outcome || (row.in_review ? 'Pending review' : 'Unavailable')} />
                        <Column field="reviewer" header="Reviewer" body={row => row.reviewer || 'Unavailable'} />
                        <Column field="duration_seconds" header="Time in Manual Review" body={duration} sortable />
                        <Column field="completed" header="Application completion" sortable
                            body={row => <Tag value={row.completed ? 'Completed' : row.in_review ? 'Not completed (in review)' : 'Not completed'}
                                severity={row.completed ? 'success' : 'warning'} />} />
                        <Column header="Manual Review notes" style={{ minWidth: '14rem' }}
                            body={row => row.notes.length ? <ul>{row.notes.map(note =>
                                <li key={note} style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{note}</li>
                            )}</ul> : '—'} />
                    </DataTable>}
                </section>
            </>}
        </section>
    );
}
