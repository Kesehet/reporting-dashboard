// Persist only navigation preferences, not report contents or credentials.
export function readSavedTab(key, availableTabs, fallback) {
    try {
        const saved = window.localStorage.getItem(key);
        return availableTabs.includes(saved) ? saved : fallback;
    } catch {
        return fallback;
    }
}

export function saveTab(key, tab) {
    try {
        window.localStorage.setItem(key, tab);
    } catch {
        // Navigation should continue when browser storage is unavailable.
    }
}
