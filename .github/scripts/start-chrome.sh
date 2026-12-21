#!/usr/bin/env bash
# Chrome headless di :9223 untuk suite browser yang memakai puppeteer.connect.
set -euo pipefail
# Ubuntu 24.04 membatasi user namespace sehingga sandbox Chrome gagal tanpa ini.
sudo sysctl -q -w kernel.apparmor_restrict_unprivileged_userns=0
profile=$(mktemp -d)
nohup "$CHROME_PATH" --headless=new --remote-debugging-port=9223 --user-data-dir="$profile" \
  --no-first-run --no-default-browser-check >/dev/null 2>&1 &
for _ in $(seq 1 75); do
  curl -fsS http://127.0.0.1:9223/json/version >/dev/null 2>&1 && exit 0
  sleep 0.2
done
echo "::error::Chrome headless tidak siap di :9223"
exit 1
