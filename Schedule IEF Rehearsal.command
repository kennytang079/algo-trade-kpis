#!/bin/zsh
set -e

cd -- "${0:A:h}"
read -r "rehearsal_date?Rehearsal date (YYYY-MM-DD, or press Return for today): "
if [[ -n "$rehearsal_date" ]]; then
    exec /opt/homebrew/bin/python3 -m algo_trade.paper_rehearsal --date "$rehearsal_date"
fi
exec /opt/homebrew/bin/python3 -m algo_trade.paper_rehearsal
