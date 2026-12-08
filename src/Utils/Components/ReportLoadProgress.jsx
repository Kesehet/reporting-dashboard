import React from 'react';
import '../../Styles/reportLoadProgress.css';

export function reportLoadPercent(loaded, total) {
    if (!Number.isFinite(loaded) || !Number.isFinite(total) || total <= 0) return 0;
    return Math.floor(Math.min(1, Math.max(0, loaded / total)) * 100);
}

export default function ReportLoadProgress({ loaded, total, loading, label = 'Loading report' }) {
    if (!total) return null;
    const percent = reportLoadPercent(loaded, total);
    if (percent === 100 && !loading) return null;
    const status = loading ? label : 'Loading incomplete';
    return (
        <div className="report-load-progress">
            <div className="report-load-progress__heading" role="status">
                <span>{status}</span>
                <strong>{percent}%</strong>
            </div>
            <div className="report-load-progress__track" role="progressbar"
                aria-label={label} aria-valuemin={0} aria-valuemax={100}
                aria-valuenow={percent} aria-valuetext={percent + '% of dates loaded'}>
                <div className="report-load-progress__fill" style={{ width: percent + '%' }} />
            </div>
        </div>
    );
}
