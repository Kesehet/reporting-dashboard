import { combineManualReviewDays, validateManualReviewBatch, manualReviewCoverage } from '../../Utils/manualReviewDays';
import { fetchDayBatches, loggerDays } from '../../Utils/transactionLoggerDays';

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


test('older backend HTTP 200 rows load progressively without daily merge metadata', async () => {
    const legacy = {
        application_id: 'C-A', application_type: 'Consumer', channel: 'Online',
        outcome: 'Approved', reviewer: 'reviewer', notes: ['Reviewed'],
        duration_seconds: 60, in_review: false, completed: true, archived: false
    };
    const pending = new Map();
    const batches = new Map();
    const failures = [];
    const fetchDay = day => new Promise(resolve => pending.set(day, resolve));
    const done = fetchDayBatches(days, fetchDay, (day, result, error) => {
        if (error) failures.push(day);
        else batches.set(day, result);
    }, undefined, 2, validateManualReviewBatch);
    pending.get(days[0]).resolve({rows: [legacy], historical: false});
    await Promise.resolve();
    expect(combineManualReviewDays(days, batches)).toEqual([expect.objectContaining(legacy)]);
    expect(batches.size).toBe(1);
    pending.get(days[1]).resolve({rows: [], historical: false});
    pending.get(days[2]).resolve({rows: [], historical: false});
    await done;
    expect(failures).toEqual([]);
    expect(batches.size).toBe(3);
});

test('legacy duplicate applications merge notes and durations without double counting rows', () => {
    const old = {application_id: 'C-A', notes: ['old'], duration_seconds: 30, in_review: false, completed: false};
    const recent = {...old, notes: ['new'], duration_seconds: 60, completed: true};
    const batches = new Map([
        [days[0], validateManualReviewBatch({rows: [recent]})],
        [days[2], validateManualReviewBatch({rows: [old]})],
    ]);
    expect(combineManualReviewDays(days, batches)).toEqual([
        expect.objectContaining({application_id: 'C-A', notes: ['old', 'new'], duration_seconds: 90, completed: true})
    ]);
});

test('invalid rows and malformed supplied metadata remain errors', () => {
    expect(() => validateManualReviewBatch({rows: [{application_id: 'C-A'}]})).toThrow();
    expect(() => validateManualReviewBatch({rows: [{application_id: 'C-A', notes: [], _review_notes: [{}]}]})).toThrow();
});


test('a selected 31-day range is not truncated to the seven-day default', async () => {
    const selected = loggerDays('2026-11-08', '2026-12-08');
    expect(selected).toHaveLength(31);
    const batches = new Map();
    const fetchDay = jest.fn(async day => ({
        rows: [], history_coverage: day < '2026-12-02' ? 'archive_only' : 'live',
        archive_job_count: 0,
    }));
    await fetchDayBatches(selected, fetchDay, (day, batch, error) => {
        expect(error).toBeUndefined();
        batches.set(day, batch);
    }, undefined, 7, validateManualReviewBatch);
    expect(fetchDay).toHaveBeenCalledTimes(31);
    expect(batches.size).toBe(31);
    expect(manualReviewCoverage(selected, batches)).toEqual({
        historical: 24,
        noHistory: selected.slice(7),
    });
});


test('90 selected days query both sources without truncating to the default window', async () => {
    const selected = loggerDays('2026-09-10', '2026-12-08');
    expect(selected).toHaveLength(90);
    const batches = new Map();
    const fetchDay = jest.fn(async day => ({
        rows: [{application_id: 'C-' + day, notes: []}],
        history_coverage: 'both', historical: false, archive_job_count: 0, workspace_job_count: 1,
    }));
    await fetchDayBatches(selected, fetchDay, (day, batch, error) => {
        expect(error).toBeUndefined();
        batches.set(day, batch);
    }, undefined, 7, validateManualReviewBatch);
    expect(fetchDay).toHaveBeenCalledTimes(90);
    expect(new Set(fetchDay.mock.calls.map(([day]) => day))).toEqual(new Set(selected));
    expect(combineManualReviewDays(selected, batches)).toHaveLength(90);
    expect(manualReviewCoverage(selected, batches)).toEqual({historical: 0, noHistory: []});
});
