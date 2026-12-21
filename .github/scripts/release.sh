#!/usr/bin/env bash
# Menjalankan alat rilis di GitHub Actions. Output lengkap hanya ditulis ke file di
# runner karena log Actions di repo publik bisa dibaca siapa saja; log hanya
# menampilkan ringkasan atau baris alasan gagal.
set -uo pipefail
log="${RUNNER_TEMP:-/tmp}/release.log"
args=()
[ -n "${BASE:-}" ] && args+=(--base "$BASE")
[ "$DRY_RUN" = "true" ] && args+=(--dry-run)

case "$MODE" in
  fast)
    cmd=(.venv/bin/python scripts/release.py --risk auto --yes) ;;
  strict)
    if [ "$DRY_RUN" != "true" ]; then
      head=$(git rev-parse --short=7 HEAD)
      if [ "${CONFIRM_SHA:-}" != "$head" ]; then
        echo "::error::Mode strict butuh confirm_sha = $head (commit HEAD)."
        exit 1
      fi
      args+=(--confirm "$CONFIRM_SHA")
    fi
    cmd=(.venv/bin/python scripts/release_strict.py) ;;
  *)
    echo "::error::Mode tidak dikenal: $MODE"
    exit 1 ;;
esac

start=$(date +%s)
"${cmd[@]}" "${args[@]}" >"$log" 2>&1
code=$?
seconds=$(( $(date +%s) - start ))

summary=$(.venv/bin/python .github/scripts/summarize-release.py "$log" "$DRY_RUN")
if [ "$code" -eq 0 ]; then
  echo "$summary (${seconds} detik)"
  printf '### Rilis %s\n\n%s (%s detik)\n' "$MODE" "$summary" "$seconds" >> "$GITHUB_STEP_SUMMARY"
else
  reason=$(grep -m1 -E '^(strict )?release failed:' "$log" | cut -c1-300)
  echo "::error::${reason:-Rilis gagal (exit $code)}"
  echo "Log lengkap sengaja tidak ditampilkan (repo publik). Untuk detail, jalankan alat rilis yang sama secara lokal."
fi
exit "$code"
