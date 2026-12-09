export function validateManualReviewBatch(batch) {
    if (!batch || !Array.isArray(batch.rows) || batch.rows.some(row =>
        !row || typeof row.application_id !== 'string' || !row.application_id ||
        !Array.isArray(row.notes) ||
        (row._review_notes != null && (!Array.isArray(row._review_notes) ||
            row._review_notes.some(visit => !visit || !Array.isArray(visit.notes)))))) {
        throw new Error('Invalid Manual Review response.');
    }
    // Older deployed backend builds return the full report row without
    // daily merge metadata. Accept those rows during rolling deployment.
    return {
        ...batch,
        rows: batch.rows.map(row => Array.isArray(row._review_notes) ? row : {
            ...row,
            _latest_review_started: null,
            _review_notes: [{started: null, notes: row.notes}],
            _legacy_review_row: true,
        }),
    };
}

export function combineManualReviewDays(days, batches) {
    const grouped = new Map();
    const time = value => value && Number.isFinite(Date.parse(value)) ? Date.parse(value) : -Infinity;
    // Process older creation dates first for deterministic tie-breaking.
    for (const day of [...days].reverse()) {
        for (const row of batches.get(day)?.rows || []) {
            if (!grouped.has(row.application_id)) grouped.set(row.application_id, []);
            grouped.get(row.application_id).push(row);
        }
    }
    return [...grouped.values()].map(rows => {
        // Without review timestamps, creation-day order is the only
        // reliable ordering available. Never drop valid legacy rows.
        const ordered = rows.some(row => row._legacy_review_row) ? rows : [...rows].sort((a, b) => {
            const first = time(a._latest_review_started), second = time(b._latest_review_started);
            return first === second ? 0 : first < second ? -1 : 1;
        });
        const latest = ordered[ordered.length - 1];
        const active = rows.some(row => row.in_review);
        const visits = rows.flatMap(row => row._review_notes).sort((a, b) => {
            const first = time(a.started), second = time(b.started);
            return first === second ? 0 : first < second ? -1 : 1;
        });
        return {
            ...latest,
            in_review: active,
            completed: latest.completed && !active,
            duration_seconds: rows.every(row => row.duration_seconds != null)
                ? rows.reduce((total, row) => total + row.duration_seconds, 0) : null,
            notes: [...new Set(visits.flatMap(visit => visit.notes))],
        };
    }).sort((a, b) => a.application_id.localeCompare(b.application_id));
}


export function manualReviewCoverage(days, batches) {
    const archiveDays = days.filter(day => {
        const batch = batches.get(day);
        return batch && (batch.history_coverage === 'archive_only' ||
            batch.history_coverage === 'retention_boundary' || batch.historical === true);
    });
    return {
        historical: archiveDays.length,
        noHistory: archiveDays.filter(day => {
            const batch = batches.get(day);
            return batch.history_coverage === 'archive_only' && batch.archive_job_count === 0;
        }),
    };
}
