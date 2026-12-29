#!/usr/bin/env bash
# Pakai commit di complete.json VPS bila ada di riwayat repo ini; bila tidak
# (rilis lama dari repo lokal sebelum pindah ke GitHub), pakai vars.DEPLOY_BASE.
set -euo pipefail
commit=$(ssh -o BatchMode=yes -o ConnectTimeout=10 biznet-sekolahdesain 'sudo -n python3 -' <<'PY'
import glob, json, os
files = glob.glob('/opt/shelly/releases/*/complete.json')
print(json.load(open(max(files, key=os.path.getmtime)))['commit'] if files else '')
PY
)
if [ -n "$commit" ] && git cat-file -e "$commit^{commit}" 2>/dev/null; then
  echo "base=" >> "$GITHUB_OUTPUT"
  echo "Base: rilis terakhir tercatat di VPS."
else
  echo "base=${FALLBACK_BASE:-}" >> "$GITHUB_OUTPUT"
  echo "Base: fallback DEPLOY_BASE."
fi
