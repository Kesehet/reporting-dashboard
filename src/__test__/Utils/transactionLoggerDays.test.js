import { loggerDays, combineLoggerDays, fetchLoggerDays, validateLoggerBatch } from '../../Utils/transactionLoggerDays';

const row = (day, id, tracking = 'CODE') => ({
    headers: ['Start Date', 'tracking_code'], rows: [[day, tracking]], row_ids: [id]
});
const empty = { headers: ['-'], rows: [['No txns found']] };

test('inclusive daily windows across month boundaries, newest first', () => {
    expect(loggerDays('2026-11-30', '2026-12-02')).toEqual(['2026-12-02', '2026-12-01', '2026-11-30']);
    expect(loggerDays('2026-12-02', '2026-12-02')).toEqual(['2026-12-02']);
    expect(() => loggerDays('2026-02-30', '2026-03-01')).toThrow();
    expect(() => loggerDays('2026-12-02', '2026-12-01')).toThrow();
});

test('merges distinct transaction IDs even with the same tracking code, ignores empty days', () => {
    const days = loggerDays('2026-11-30', '2026-12-03');
    const batches = new Map([
        [days[0], row(days[0], '9007199254740993')],
        [days[1], row(days[1], '9007199254740993')],
        [days[2], row(days[2], '9007199254740994')],
        [days[3], validateLoggerBatch(empty)],
    ]);
    expect(combineLoggerDays(days, batches)).toEqual({
        headers: ['Start Date', 'tracking_code'],
        rows: [[days[0], 'CODE'], [days[2], 'CODE']],
        row_ids: ['9007199254740993', '9007199254740994']
    });
});

test('rejects malformed responses instead of treating them as empty', () => {
    expect(() => validateLoggerBatch({error: 'JM unavailable'})).toThrow();
    expect(() => validateLoggerBatch({headers: ['tracking_code'], rows: [['x']]})).toThrow();
});

test('fetches at most three days concurrently, publishes early rows and reports failed days', async () => {
    const days = loggerDays('2026-12-01', '2026-12-05');
    const pending = new Map();
    const fetchDay = jest.fn(day => new Promise((resolve, reject) => pending.set(day, {resolve, reject})));
    const onDay = jest.fn();
    const done = fetchLoggerDays(days, fetchDay, onDay);
    expect(fetchDay).toHaveBeenCalledTimes(3);
    pending.get(days[1]).resolve(row(days[1], '1'));
    await Promise.resolve();
    expect(onDay).toHaveBeenCalledWith(days[1], row(days[1], '1'), undefined);
    expect(fetchDay).toHaveBeenCalledTimes(4);
    pending.get(days[0]).reject(new Error('unavailable'));
    await Promise.resolve();
    expect(onDay.mock.calls[1][0]).toBe(days[0]);
    expect(onDay.mock.calls[1][2]).toBeInstanceOf(Error);
    expect(fetchDay).toHaveBeenCalledTimes(5);
    for (const day of days.slice(2)) pending.get(day).resolve(empty);
    await done;
    expect(onDay).toHaveBeenCalledTimes(5);
});

test('cancelled searches do not publish or start queued dates', async () => {
    const controller = new AbortController();
    const days = loggerDays('2026-12-01', '2026-12-04');
    let release;
    const fetchDay = jest.fn(() => new Promise(resolve => {release = resolve;}));
    const onDay = jest.fn();
    const done = fetchLoggerDays(days, fetchDay, onDay, controller.signal, 1);
    controller.abort();
    release(empty);
    await done;
    expect(onDay).not.toHaveBeenCalled();
    expect(fetchDay).toHaveBeenCalledTimes(1);
});
