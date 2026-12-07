export function loggerDays(start, end) {
    const parse = value => {
        if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error('Invalid date range');
        const date = new Date(value + 'T00:00:00Z');
        if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) throw new Error('Invalid date range');
        return date;
    };
    const first = parse(start), last = parse(end);
    if (first > last) throw new Error('Invalid date range');
    const days = [];
    for (let day = last; day >= first; day.setUTCDate(day.getUTCDate() - 1)) {
        days.push(day.toISOString().slice(0, 10));
    }
    return days;
}

export function combineLoggerDays(days, batches) {
    const headers = [], entries = new Map();
    for (const day of days) {
        const batch = batches.get(day);
        if (!batch || batch.rows.length === 0) continue;
        for (const header of batch.headers) {
            if (!headers.includes(header)) headers.push(header);
        }
        batch.rows.forEach((row, index) => {
            const id = String(batch.row_ids[index]);
            if (!entries.has(id)) {
                entries.set(id, Object.fromEntries(batch.headers.map((header, col) => [header, row[col]])));
            }
        });
    }
    const ordered = Array.from(entries.entries());
    ordered.sort((a, b) => String(b[1]['Start Date'] || '').localeCompare(String(a[1]['Start Date'] || '')));
    return {
        headers,
        rows: ordered.map(([, row]) => headers.map(header => row[header] ?? null)),
        row_ids: ordered.map(([id]) => id),
    };
}

export function validateLoggerBatch(batch) {
    if (!batch || !Array.isArray(batch.headers) || !Array.isArray(batch.rows)) throw new Error('Invalid transaction response');
    if (batch.headers.length === 1 && batch.headers[0] === '-' &&
        batch.rows.length === 1 && batch.rows[0]?.[0] === 'No txns found') {
        return { headers: [], rows: [], row_ids: [] };
    }
    if (!Array.isArray(batch.row_ids) || batch.row_ids.length !== batch.rows.length ||
        batch.row_ids.some(id => typeof id !== 'string' || !id) ||
        batch.rows.some(row => !Array.isArray(row) || row.length !== batch.headers.length)) {
        throw new Error('Invalid transaction response');
    }
    return batch;
}

export function fetchLoggerDays(days, fetchDay, onDay, signal, concurrency = 3) {
    return fetchDayBatches(days, fetchDay, onDay, signal, concurrency, validateLoggerBatch);
}

export async function fetchDayBatches(days, fetchDay, onDay, signal, concurrency, validate) {
    let next = 0;
    const worker = async () => {
        while (!signal?.aborted && next < days.length) {
            const day = days[next++];
            let batch, error;
            try {
                batch = validate(await fetchDay(day));
            } catch (caught) {
                error = caught || new Error('Transaction request failed');
            }
            if (!signal?.aborted) onDay(day, batch, error);
        }
    };
    await Promise.all(Array.from({ length: Math.min(concurrency, days.length) }, worker));
}
