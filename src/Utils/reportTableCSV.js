function csvValue(value) {
    if (value == null) return '""';
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    let text = typeof value === 'object' ? JSON.stringify(value) : String(value);
    // Protect text opened as a spreadsheet from formula execution.
    if (/^[\s\uFEFF]*[=+\-@]|^[\t\r\n]/.test(text)) text = "'" + text;
    return '"' + text.replace(/"/g, '""') + '"';
}

export function reportTableCSV(headers, rows) {
    return '\uFEFF' + [headers, ...rows].map(row => row.map(csvValue).join(',')).join('\r\n') + '\r\n';
}
