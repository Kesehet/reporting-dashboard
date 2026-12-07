import { combineManualReviewDays, validateManualReviewBatch } from '../../Utils/manualReviewDays';
import { fetchDayBatches } from '../../Utils/transactionLoggerDays';

function row(id, started, active, seconds, notes, archived = false) {
    return {
        application_id: id, _latest_review_started: started,
        _review_notes: [{started, notes}], notes, in_review: active,
        completed: !active, duration_seconds: seconds, archived,
    };
}
const days = ['2026-12-03', '2026-12-02', '2026-12-01'];
const batch = (...rows) => ({rows, archive_saved: true});

test('merges application visits across days, preserving notes, duration and active status', () => {
    const old = row('C-A', '2026-12-01T12:00:00Z', true, 120, ['first'], true);
    const recent = row('C-A', '2026-12-03T09:00:00Z', false, 180, ['second', 'first']);
    const other = row('B-B', '2026-12-03T10:00:00Z', false, 60, []);
    const combined = combineManualReviewDays(days, new Map([
        [days[0], batch(recent, other)], [days[1], batch()], [days[2], batch(old)]
    ]));
    expect(combined.map(r => r.application_id)).toEqual(['B-B', 'C-A']);
    expect(combined[1]).toMatchObject({duration_seconds: 300, notes: ['first', 'second'],
        in_review: true, completed: false, archived: false});
});

test('an unavailable duration is not silently counted as zero', () => {
    const old = row('C-A', '2026-12-01T12:00:00Z', false, null, []);
    const recent = row('C-A', '2026-12-03T09:00:00Z', false, 60, []);
    const [merged] = combineManualReviewDays(days, new Map([[days[0], batch(recent)], [days[2], batch(old)]]));
    expect(merged.duration_seconds).toBeNull();
});

test('publishes each finished day while remaining dates are loading', async () => {
    const pending = new Map();
    const fetchDay = jest.fn(day => new Promise((resolve, reject) => pending.set(day, {resolve, reject})));
    const onDay = jest.fn();
    const done = fetchDayBatches(days, fetchDay, onDay, undefined, 2, validateManualReviewBatch);
    expect(fetchDay).toHaveBeenCalledTimes(2);
    const first = batch(row('C-A', '2026-12-02T12:00:00Z', false, 60, []));
    pending.get(days[1]).resolve(first);
    await Promise.resolve();
    expect(onDay).toHaveBeenCalledWith(days[1], first, undefined);
    expect(fetchDay).toHaveBeenCalledTimes(3);
    pending.get(days[0]).reject(new Error('Unavailable'));
    pending.get(days[2]).resolve(batch());
    await done;
    expect(onDay.mock.calls.find(call => call[0] === days[0])[2]).toBeInstanceOf(Error);
    expect(onDay).toHaveBeenCalledTimes(3);
});

test('malformed report is rejected, and a database warning is preserved', () => {
    expect(() => validateManualReviewBatch({error: 'Unavailable'})).toThrow();
    expect(validateManualReviewBatch({rows: [], archive_saved: false}).archive_saved).toBe(false);
});
