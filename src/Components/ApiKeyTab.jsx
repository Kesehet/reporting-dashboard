import React, { useEffect, useRef, useState } from 'react';
import apiBaseUrl from '../Services/apiBaseUrl';
import sessionHeaders from '../Services/sessionHeaders';

export default function ApiKeyTab() {
    const [apiKey, setApiKey] = useState('');
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState('');
    const [copyStatus, setCopyStatus] = useState('');
    const inputRef = useRef(null);

    useEffect(() => {
        const controller = new AbortController();
        fetch(apiBaseUrl() + '/api-key/current', {
            headers: sessionHeaders(),
            credentials: 'same-origin',
            cache: 'no-store',
            signal: controller.signal,
        }).then(async response => {
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || 'Unable to retrieve API key.');
            if (typeof data.api_key !== 'string' || !data.api_key) throw new Error('API key is not configured.');
            if (!controller.signal.aborted) setApiKey(data.api_key);
        }).catch(err => {
            if (!controller.signal.aborted) setError(err.message || 'Unable to retrieve API key.');
        }).finally(() => {
            if (!controller.signal.aborted) setLoading(false);
        });
        return () => controller.abort();
    }, []);

    async function copyKey() {
        setCopyStatus('');
        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(apiKey);
                setCopyStatus('Copied!');
                return;
            }
        } catch (_) {
            // Fall back to selection for browsers without clipboard permission.
        }
        inputRef.current?.focus();
        inputRef.current?.select();
        try {
            if (document.execCommand('copy')) {
                setCopyStatus('Copied!');
                return;
            }
        } catch (_) {
            // The selected key can still be copied manually.
        }
        setCopyStatus('Press Ctrl+C or use your browser’s Copy command.');
    }

    return (
        <div style={{ padding: '16px' }}>
            <h2>API Key</h2>
            {loading && <div role="status">Loading...</div>}
            {error && <div role="alert">{error}</div>}
            {apiKey && (
                <>
                    <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                        <input ref={inputRef} aria-label="API key" className="p-inputtext p-component"
                            style={{ flex: '1 1 280px', minWidth: 0 }} value={apiKey} readOnly />
                        <button type="button" className="p-button p-component" onClick={copyKey}>
                            <i className="pi pi-copy" aria-hidden="true" style={{ marginRight: '8px' }} />Copy
                        </button>
                    </div>
                    <div role="status" style={{ marginTop: '8px' }}>{copyStatus}</div>
                </>
            )}
        </div>
    );
}
