import React, { useEffect, useState } from 'react';
import { DataTable } from 'primereact/datatable';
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
    const [rows, setRows] = useState(null);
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

    function exportReport() {
        if (!query || !rows) return;
        const records = [
            ['Manual Review Report'],
            ['Created from', query.start],
            ['Created through', query.end],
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

    function run(event) {
        event.preventDefault();
        setRows(null);
        setError('');
        setLoading(true);
        setQuery({ start, end });
    }

    return (
        <section className="w3-container manual-review" aria-labelledby="manual-review-title">
            <header className="manual-review__panel">
                <h1 id="manual-review-title">Manual Review Report</h1>

                <form onSubmit={run} className="manual-review__controls">
                    <label>Created from <input type="date" required value={start} max={end}
                        onChange={event => setStart(event.target.value)} /></label>
                    <label>Created through <input type="date" required value={end} min={start}
                        onChange={event => setEnd(event.target.value)} /></label>
                    <Button type="submit" label="Run report" icon="pi pi-search" loading={loading} />
                    <Button type="button" label="Export CSV" icon="pi pi-download"
                        onClick={exportReport} disabled={!rows || loading} />
                </form>
            </header>

            {error && <div className="manual-review__message" role="alert">{error}</div>}
            {rows && <>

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
                        <div><dt>Sent to Manual Review</dt><dd>{filtered.length}</dd></div>
                        <div><dt>Completed after Manual Review</dt><dd>{completed}</dd></div>
                        <div><dt>Not completed after Manual Review</dt><dd>{incomplete}</dd></div>
                    </dl>
                </section>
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
