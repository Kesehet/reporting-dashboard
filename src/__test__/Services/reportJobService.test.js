import { fetchReportDay } from '../../Services/reportJobService';

const id = 'a'.repeat(32);
const payload = { rows: [[1]], headers: ['ID'], row_ids: ['1'] };
const response = value => ({ ok: true, status: 200, json: async () => value });

beforeEach(() => {
    global.fetch = jest.fn();
    localStorage.clear();
    localStorage.setItem('token', 'test');
});

test('returns cached data immediately without polling', async () => {
    fetch.mockResolvedValueOnce(response({status: 'complete', result: payload}));
    expect(await fetchReportDay('transactions', '2026-12-09', {formCode: 'fnb-consumer'})).toEqual(payload);
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(fetch.mock.calls[0][1].method).toBe('POST');
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({day: '2026-12-09', form_code: 'fnb-consumer'});
});

test('preserves partial rows rather than throwing away a failed date', async () => {
    const result = {...payload, incomplete: true};
    fetch.mockResolvedValueOnce(response({status: 'incomplete', result}));
    expect(await fetchReportDay('transactions', '2026-12-09')).toEqual(result);
});

test('closing view aborts polling without sending cancellation to server', async () => {
    const controller = new AbortController();
    fetch.mockResolvedValueOnce(response({status: 'queued', id}));
    const pending = fetchReportDay('manual-review', '2026-12-09', {signal: controller.signal});
    controller.abort();
    await expect(pending).rejects.toMatchObject({name: 'AbortError'});
    expect(fetch).toHaveBeenCalledTimes(1);
});

test('failed job is reported as failure, not empty rows', async () => {
    fetch.mockResolvedValueOnce(response({status: 'failed', id}));
    await expect(fetchReportDay('manual-review', '2026-12-09')).rejects.toThrow('could not be loaded');
});
