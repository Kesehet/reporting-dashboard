import apiBaseUrl from './apiBaseUrl';
import sessionHeaders from './sessionHeaders';

function delay(signal) {
    return new Promise((resolve, reject) => {
        if (signal?.aborted) return reject(new DOMException('Cancelled', 'AbortError'));
        const abort = () => {
            clearTimeout(timer);
            reject(new DOMException('Cancelled', 'AbortError'));
        };
        const timer = setTimeout(() => {
            signal?.removeEventListener('abort', abort);
            resolve();
        }, 2000);
        signal?.addEventListener('abort', abort, { once: true });
    });
}

export async function fetchReportDay(kind, day, { formCode, signal } = {}) {
    const url = `${apiBaseUrl()}/reports/jobs/${kind}`;
    const options = { credentials: 'same-origin', cache: 'no-store', signal,
        headers: { ...sessionHeaders(), 'Content-Type': 'application/json' } };
    const start = () => fetch(url, { ...options, method: 'POST',
        body: JSON.stringify({ day, form_code: formCode }) });
    let response = await start();
    // A backend restart or bounded result retention can invalidate a job ID.
    // Reattach once, rather than dropping the report immediately.
    let reattached = false;
    while (true) {
        if (!response.ok) throw new Error(`Report API HTTP ${response.status}`);
        const job = await response.json();
        if (job.status === 'complete' || job.status === 'incomplete') {
            if (!job.result) throw new Error('Missing report result');
            return job.result;
        }
        if (job.status === 'failed') throw new Error('Report date could not be loaded');
        if (!['queued', 'running'].includes(job.status) || !/^[0-9a-f]{32}$/.test(job.id))
            throw new Error('Invalid report job response');
        await delay(signal);
        response = await fetch(`${url}/${job.id}`, options);
        if (response.status === 404 && !reattached) {
            reattached = true;
            response = await start();
        }
    }
}
