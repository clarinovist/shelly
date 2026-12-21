#!/usr/bin/env python3
"""Strict, explicit release path for high-risk code-only changes.

This is the documented strict path behind DEPLOYMENT.md, not a way to lower the
fast tool's classification. It always runs every gate below, refuses schema or
base-image changes, and requires the operator to confirm the commit SHA.

  .venv/bin/python scripts/release_strict.py --dry-run
  .venv/bin/python scripts/release_strict.py --confirm <short-sha>
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

if __package__:
    from . import release
else:  # Direct execution: python scripts/release_strict.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts import release

# Strict releases are code-only overlays. Schema, dependency and base-image
# changes need their own approved migration/build path.
FORBIDDEN_PATHS = (
    "app/db.py", "app/production_workflow_schema.py", "Dockerfile", "compose.yaml",
    "requirements.txt", "requirements.lock", "requirements-dev.txt", ".env.example",
)
BROWSER_RULES = (
    (("app/main.py", "app/billing.py", "app/daily_energy.py", "app/static/app.js",
      "app/static/styles.css", "app/static/index.html"), "tests/run-workspace-browser.py"),
    (("app/billing.py", "app/collector.py"), "tests/run-daily-energy-browser.py"),
    (("app/production.py",), "tests/run-workspace-browser.py"),
    (("app/production_entries.py", "app/production_inventory_sources.py", "app/static/production"),
     "tests/run-production-workflow-browser.py"),
    (("app/owners.py", "app/static/admin-tables.js"), "tests/run-admin-tables-browser.py"),
    (("app/security.py", "app/production_kiosk.py", "app/static/kiosk"), "tests/run-production-kiosk-browser.py"),
)
UI_SUFFIXES = (".js", ".mjs", ".css")
LOG_ERRORS = ("Traceback", "ERROR", "CRITICAL", "Collector maintenance failed")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", help="Git base commit; defaults to the deployed commit recorded on the VPS")
    parser.add_argument("--name", help="Short release label; defaults to 'audit'")
    parser.add_argument("--confirm", help="Required short commit SHA acknowledgement")
    parser.add_argument("--dry-run", action="store_true", help="Print scope and gates without running or deploying")
    parser.add_argument("--skip-browser", action="store_true",
                        help="Skip browser suites for a change pytest already covers; refused for JS/CSS; needs --reason")
    parser.add_argument("--reason", help="Why the browser suites are irrelevant; recorded in the release manifest")
    return parser.parse_args()


def scope_error(base, changed, runtime_files):
    blocked = sorted(set(changed) & set(FORBIDDEN_PATHS))
    if blocked:
        raise RuntimeError("Strict code-only releases refuse schema/dependency changes: " + ", ".join(blocked))
    missing = [name for name in runtime_files if not (release.PROJECT_ROOT / name).is_file()]
    added = [name for name in runtime_files if subprocess.run(
        ("git", "cat-file", "-e", f"{base}:{name}"), cwd=release.PROJECT_ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode]
    if missing or added:
        raise RuntimeError("Strict releases do not add or delete runtime files: " + ", ".join(missing + added))


def strict_browsers(runtime_files, skip_reason=None):
    if skip_reason is not None:
        return skipped_browsers(runtime_files, skip_reason)
    joined = "\n".join(runtime_files)
    selected = []
    for needles, browser in BROWSER_RULES:
        if any(needle in joined for needle in needles) and browser not in selected:
            selected.append(browser)
    if not selected:
        raise RuntimeError("No browser suite covers this strict change; add one before deploying")
    return selected


def skipped_browsers(runtime_files, reason):
    if not reason.strip():
        raise RuntimeError("--skip-browser needs --reason explaining why no browser suite is relevant")
    ui_files = [name for name in runtime_files if name.endswith(UI_SUFFIXES)]
    if ui_files:
        raise RuntimeError("Browser suites cannot be skipped for JS/CSS changes: " + ", ".join(ui_files))
    return []


def remote_log_errors():
    log = release.ssh("docker logs --since 10m suryakita-shelly 2>&1 || true", capture=True, timeout=30)
    return [line for line in log.splitlines() if any(word in line for word in LOG_ERRORS)]


def local_gates(base, changed, browsers):
    begun = time.monotonic()
    release.run(("git", "diff", "--check", f"{base}..HEAD"))
    release.run((str(release.LOCAL_PYTHON), "-m", "pip", "check"), timeout=300)
    for name in (item for item in changed if item.endswith((".js", ".mjs")) and (release.PROJECT_ROOT / item).is_file()):
        release.run(("node", "--check", name))
    release.run(("node", "--test", "tests/production-period.test.mjs"), timeout=60)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "DISABLE_COLLECTOR": "true",
           "DISABLE_TELEGRAM_RECEIVER": "true", "SHELLY_WORKFLOW_ENABLED": "false",
           "SHELLY_WORKFLOW_POSTING": "false"}
    release.run((str(release.LOCAL_PYTHON), "-m", "pytest", "tests", "-q", "-W", "error",
                 "-p", "no:cacheprovider"), env=env, timeout=1800)
    for browser in browsers:
        with release.browser_session(browser):
            release.run((str(release.LOCAL_PYTHON), browser), timeout=300)
    return round(time.monotonic() - begun, 2)


def main():
    args = parse_args()
    branch = release.output("git", "branch", "--show-current")
    if branch != "main":
        # A temporary clean worktree is detached; it is acceptable only when its
        # HEAD is exactly the commit main points at.
        if branch or release.output("git", "rev-parse", "HEAD") != release.output("git", "rev-parse", "main"):
            raise RuntimeError("Strict release tool only operates from main or a detached worktree at main")
    if release.output("git", "status", "--porcelain"):
        raise RuntimeError("Working tree must be clean; commit the intended release first")
    commit = release.output("git", "rev-parse", "HEAD")
    if not args.dry_run and args.confirm != commit[:7]:
        raise RuntimeError(f"Pass --confirm {commit[:7]} to acknowledge this exact commit")
    baseline = release.remote_baseline()
    if baseline["health"] != "healthy" or "SHELLY_WORKFLOW_POSTING=false" not in baseline["flags"]:
        raise RuntimeError("Production baseline is not healthy or stock posting is not safely disabled")
    base = release.deployed_base(args.base)
    changed = release.tracked_changes(base)
    runtime_files = release.relevant_runtime_files(changed)
    if not runtime_files:
        print(json.dumps({"status": "no_runtime_changes", "base": base, "head": commit}, indent=2))
        return
    scope_error(base, changed, runtime_files)
    skip_reason = (args.reason or "") if args.skip_browser else None
    browsers = strict_browsers(runtime_files, skip_reason)
    summary = {"release": None, "commit": commit, "base": base, "risk": "strict",
               "files": runtime_files, "browsers": browsers, "browser_skip_reason": skip_reason,
               "production_image": baseline["image"]}
    print(json.dumps(summary, indent=2))
    if args.dry_run:
        return
    errors = remote_log_errors()
    if errors:
        raise RuntimeError("Existing runtime log errors must be resolved first:\n" + "\n".join(errors[:10]))
    gate_seconds = local_gates(base, changed, browsers)
    release_id = f"strict-{release.slug(args.name or 'audit')}-{commit[:7]}-{time.strftime('%Y%m%d-%H%M%S')}"
    cache = release.PROJECT_ROOT / "private/release-cache"
    cache.mkdir(parents=True, exist_ok=True)
    base_tar = cache / (baseline["image"].removeprefix("sha256:") + ".tar")
    if not base_tar.is_file():
        release.export_base_image(base_tar)
    with tempfile.TemporaryDirectory(prefix="shelly-strict-") as temporary:
        stage = Path(temporary)
        candidate_tar = stage / "candidate-image.tar"
        tag = "suryakita-shelly:" + release_id
        candidate_id = release.build_overlay(base_tar, candidate_tar, baseline["image"], tag, runtime_files, commit)
        candidate_cache = cache / (candidate_id.removeprefix("sha256:") + ".tar")
        manifest = {**summary, "release_id": release_id, "candidate_image": candidate_id,
                    "base_image": baseline["image"], "candidate_tag": tag,
                    "rollback_tag": tag + "-previous", "strict": True,
                    "files": {name: release.sha_file(release.PROJECT_ROOT / name) for name in runtime_files},
                    "added_files": [], "new_tables": [], "altered_tables": [],
                    "release_helper": release.sha_file(release.PROJECT_ROOT / "scripts/release_remote.py"),
                    "archive_sha256": release.sha_file(candidate_tar), "gate_seconds": gate_seconds}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2))
        for name in runtime_files:
            destination = stage / "candidate" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(release.PROJECT_ROOT / name, destination)
        release.upload_release(stage, release_id)
        shutil.copy2(candidate_tar, candidate_cache)
        for cached in cache.glob("*.tar"):
            if cached not in {base_tar, candidate_cache}:
                cached.unlink()
    print(release.remote_action("prepare", release_id, timeout=120))
    print(release.remote_action("deploy", release_id, timeout=600))
    print(release.remote_action("verify", release_id, timeout=90))
    release.live_smoke(manifest)
    print(release.remote_action("cleanup", release_id, timeout=120))
    if base_tar != candidate_cache and base_tar.exists():
        base_tar.unlink()
    evidence = release.PROJECT_ROOT / "private" / release_id
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "summary.json").write_text(json.dumps({**manifest, "live_smoke": True, "completed": True}, indent=2))
    print(json.dumps({"released": release_id, "image": candidate_id, "gate_seconds": gate_seconds,
                      "strict": True, "browsers": browsers,
                      "rollback": f"{release.REMOTE_ROOT}/releases/{release_id}/rollback-code.sh"}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, RuntimeError, TimeoutError) as error:
        print(f"strict release failed: {error}", file=sys.stderr)
        raise SystemExit(1)
