#!/usr/bin/env bash
# Run the same synchronization logic from Windows Git Bash.
set -euo pipefail

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
script_path="$(cygpath -w "$script_dir/sync-to-estore.ps1")"

if ! command -v powershell.exe >/dev/null 2>&1; then
    echo "Windows PowerShell (powershell.exe) is required." >&2
    exit 1
fi

if (( $# > 1 )); then
    echo "Usage: bash sync-to-estore.sh [destination]" >&2
    exit 2
fi

args=()
if (( $# == 1 )); then
    args+=(-Destination "$(cygpath -aw "$1")")
fi

export MSYS2_ARG_CONV_EXCL='*'
exec powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script_path" "${args[@]}"
