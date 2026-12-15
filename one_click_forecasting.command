#!/bin/sh
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
    echo "Missing project Python. See docs/forecasting_walkthrough.md for setup." >&2
    exit 1
fi
exec .venv/bin/python one_click_forecasting.py "$@"
