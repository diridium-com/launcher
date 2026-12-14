#!/usr/bin/env bash
# apt-get update on a GitHub-hosted Ubuntu runner, without the Microsoft package source
# (packages.microsoft.com) that the runner image comes with. CI installs nothing from it,
# and apt-get update fails outright when any source fails: on 2026-12-13 that source
# answered 403 and failed the launch job before the test started.
set -euo pipefail

for f in /etc/apt/sources.list.d/*; do
  [ -f "$f" ] || continue
  if grep -q 'packages\.microsoft\.com' "$f"; then
    # Moved out of sources.list.d rather than renamed inside it, where apt would print
    # a notice about a file with an unknown extension.
    echo "Not using $f (packages.microsoft.com)"
    sudo mkdir -p /etc/apt/sources.list.d.unused
    sudo mv "$f" /etc/apt/sources.list.d.unused/
  fi
done

# If the image ever keeps that source somewhere else, say so on the run's summary page
# rather than doing nothing quietly.
if grep -rqs 'packages\.microsoft\.com' /etc/apt/sources.list /etc/apt/sources.list.d/; then
  echo "::warning::An apt source outside the moved files still names packages.microsoft.com; apt-get update fails if that server does."
fi

sudo apt-get update
