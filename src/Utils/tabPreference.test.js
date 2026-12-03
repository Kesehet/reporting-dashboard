import { readSavedTab, saveTab } from './tabPreference';

const key = 'reporting-dashboard.test-tab';
const choices = ['transactions', 'manual-review'];

beforeEach(() => window.localStorage.clear());

test('restores the last selected tab', () => {
    saveTab(key, 'transactions');
    expect(readSavedTab(key, choices, 'manual-review')).toBe('transactions');
});

test('falls back when nothing has been saved', () => {
    expect(readSavedTab(key, choices, 'manual-review')).toBe('manual-review');
});

test.each(['loading', 'removed-tab'])('rejects invalid saved tab %s', tab => {
    saveTab(key, tab);
    expect(readSavedTab(key, choices, 'manual-review')).toBe('manual-review');
});

test('keeps separate navigation preferences', () => {
    saveTab(key, 'transactions');
    saveTab(key + '.other', 'manual-review');
    expect(readSavedTab(key, choices, 'manual-review')).toBe('transactions');
    expect(readSavedTab(key + '.other', choices, 'transactions')).toBe('manual-review');
});
