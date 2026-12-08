import React from 'react';
import { render, screen } from '@testing-library/react';
import ReportLoadProgress, { reportLoadPercent } from '../../Utils/Components/ReportLoadProgress';
import { reportTableCSV } from '../../Utils/reportTableCSV';

test('progress is based on successful daily batches, including zero and completion', () => {
    expect(reportLoadPercent(0, 7)).toBe(0);
    expect(reportLoadPercent(3, 7)).toBe(42);
    expect(reportLoadPercent(7, 7)).toBe(100);
    expect(reportLoadPercent(10, 7)).toBe(100);
    expect(reportLoadPercent(0, 0)).toBe(0);
});

test('partial failures retain actual progress and completed retries remove the bar', () => {
    const { rerender } = render(<ReportLoadProgress loaded={3} total={7} loading={true} />);
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('42');
    rerender(<ReportLoadProgress loaded={6} total={7} loading={false} />);
    expect(screen.getByText('Loading incomplete')).toBeTruthy();
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('85');
    rerender(<ReportLoadProgress loaded={7} total={7} loading={false} />);
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.queryByRole('status')).toBeNull();
    rerender(<ReportLoadProgress loaded={0} total={7} loading={true} />);
    expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('0');
});

test('CSV escapes commas, quotes, newlines, JSON and spreadsheet formulas', () => {
    const csv = reportTableCSV(['A', 'B'], [
        ['comma, here', 'quote "here"'],
        ['=1+2', 'line\nbreak'],
        [true, {a:1,b:2}],
        [null, 42],
    ]);
    expect(csv).toBe('\uFEFF"A","B"\r\n"comma, here","quote ""here"""\r\n"\'=1+2","line\nbreak"\r\ntrue,"{""a"":1,""b"":2}"\r\n"",42\r\n');
});
