export function validateManualReviewBatch(batch) {
    if (!batch || !Array.isArray(batch.rows) || batch.rows.some(row =>
        !row || typeof row.application_id !== 'string' || !row.application_id ||
        !Array.isArray(row.notes) || !Array.isArray(row._review_notes))) {
        throw new Error('Invalid Manual Review response.');
    }
    return batch;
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
        const ordered = [...rows].sort((a, b) => {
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
