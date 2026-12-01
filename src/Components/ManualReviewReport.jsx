import React, { useEffect, useState } from 'react';
import { DataTable } from 'primereact/datatable';
import { Chart } from 'primereact/chart';
import { Button } from 'primereact/button';
import { Tag } from 'primereact/tag';
import '../Styles/manualReviewReport.css';
import { Column } from 'primereact/column';
import sessionHeaders from '../Services/sessionHeaders';

import apiBaseUrl from '../Services/apiBaseUrl';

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

export default function ManualReviewReport({ onApplicationSelect } = {}) {
    const [end, setEnd] = useState(() => localDate(new Date()));
    const [start, setStart] = useState(() => {
        const date = new Date();
        date.setDate(date.getDate() - 6);
        return localDate(date);
    });
    const [query, setQuery] = useState(null);
    const [rows, setRows] = useState(null);
    const [historical, setHistorical] = useState(false);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState('');
    const [type, setType] = useState('');
    const [channel, setChannel] = useState('');
    const [completion, setCompletion] = useState('');

    useEffect(() => {
        if (!query) return undefined;
        const controller = new AbortController();
        const params = new URLSearchParams({ start_date: query.start, end_date: query.end });
        async function load() {
            try {
                const response = await fetch(`${apiBaseUrl()}/reports/manual-review?${params}`, {
                    headers: sessionHeaders(),
                    cache: 'no-store',
                    signal: controller.signal,
                });
                const result = await response.json();
                if (!response.ok) throw new Error(result.error || 'Unable to load Manual Review.');
                if (!controller.signal.aborted) {
                    setRows(result.rows);
                    setHistorical(Boolean(result.historical));
                }
            } catch (failure) {
                if (!controller.signal.aborted) setError(failure.message);
            } finally {
                if (!controller.signal.aborted) setLoading(false);
            }
        }
        load();
        return () => controller.abort();
    }, [query]);

    const filtered = (rows || []).filter(row =>
        (!type || row.application_type === type) && (!channel || row.channel === channel));
    const completed = filtered.filter(row => row.completed).length;

    const incomplete = filtered.length - completed;
    const displayed = filtered.filter(row => !completion ||
        (completion === 'completed' ? row.completed : !row.completed));
    const statusData = {
        labels: ['Completed', 'Not completed'],
        datasets: [{ data: [completed, incomplete], backgroundColor: ['#003975', '#dfa54f'] }],
    };

    function run(event) {
        event.preventDefault();
        setRows(null);
        setHistorical(false);
        setError('');
        setLoading(true);
        setQuery({ start, end });
    }

    return (
        <section className="w3-container manual-review" aria-labelledby="manual-review-title">
            <header className="manual-review__panel">
                <h1 id="manual-review-title">Manual Review Report</h1>
                <p>Choose up to 31 days by application creation date. Older applications are loaded from saved Workspace history where available.</p>
                <form onSubmit={run} className="manual-review__controls">
                    <label>Created from <input type="date" required value={start} max={end}
                        onChange={event => setStart(event.target.value)} /></label>
                    <label>Created through <input type="date" required value={end} min={start}
                        onChange={event => setEnd(event.target.value)} /></label>
                    <Button type="submit" label="Run report" icon="pi pi-search" loading={loading} />
                </form>
            </header>
            {loading && <p className="manual-review__message" role="status">Loading Manual Review history…</p>}
            {error && <p className="manual-review__message" role="alert">{error}</p>}
            {rows && <>
                {historical && <p className="manual-review__message" role="status">Historical coverage depends on saved Workspace snapshots. Archived outcomes and completion reflect the last captured state; applications purged before archiving cannot be recovered.</p>}
                <div className="manual-review__overview">
                    <section className="manual-review__panel">
                        <h2>Review summary</h2>
                        <p>Applications created {query.start} through {query.end}</p>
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
                        <p>Counts reflect the selected application type and channel, including applications still in review. The completion filter narrows the table only.</p>
                        <dl className="manual-review__metrics" aria-live="polite">
                            <div><dt>Sent to Manual Review</dt><dd>{filtered.length}</dd></div>
                            <div><dt>Completed after Manual Review</dt><dd>{completed}</dd></div>
                            <div><dt>Not completed after Manual Review</dt><dd>{incomplete}</dd></div>
                        </dl>
                    </section>
                    <section className="manual-review__panel manual-review__status">
                        <h2>Application status</h2>
                        {filtered.length > 0 ? (
                            <Chart type="pie" data={statusData}
                                options={{ maintainAspectRatio: false, plugins: { legend: { position: 'bottom' } } }}
                                style={{ height: '185px' }}
                                aria-label={`${completed} completed, ${incomplete} not completed`} />
                        ) : <p>No applications match these filters.</p>}
                    </section>
                </div>
                <section className="manual-review__panel">
                    <h2>Applications</h2>
                    <DataTable size="small" stripedRows value={displayed} dataKey="application_id" paginator rows={25} scrollable
                        emptyMessage="No applications match these filters.">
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
                    </DataTable>
                </section>
            </>}
        </section>
    );
}
