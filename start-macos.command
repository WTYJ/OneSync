#!/bin/zsh

cd -- "${0:A:h}" || exit 1
supports_qt() {
    [[ -n "$1" ]] && "$1" -c 'from PySide6 import QtWidgets' >/dev/null 2>&1
}

python_path="$PWD/.venv/bin/python"
if ! supports_qt "$python_path"; then
    python_path=$(command -v python3)
fi
if ! supports_qt "$python_path"; then
    printf 'Set up the Qt environment using the steps in README.md. Press Return to close.\n'
    read -r reply
    exit 1
fi

"$python_path" sync_qt.py "$@"
result=$?
if (( result != 0 )); then
    printf '\nQt exited with status %d. Press Return to close.\n' "$result"
    read -r reply
fi
exit "$result"
