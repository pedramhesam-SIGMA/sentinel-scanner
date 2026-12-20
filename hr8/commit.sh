#!/usr/bin/env bash
# Called by hr8_paper.py after each slot. Pushes the log to branch hr8-log; never touches main. Failures are not fatal.
cd "$(dirname "$0")" || exit 0
git add log >/dev/null 2>&1 || exit 0
git diff --cached --quiet && exit 0
git commit -q -m "hr8 log $(date -u +%Y-%m-%dT%H:%MZ)" || exit 0
for i in 1 2 3; do
  git push -q origin HEAD:hr8-log && exit 0
  git pull -q --rebase origin hr8-log || git rebase --abort
  sleep $((i * 5))
done
exit 0
