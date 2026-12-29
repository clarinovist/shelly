#!/usr/bin/env python3
"""One-command, risk-based Shelly release over SSH.

Examples:
  .venv/bin/python scripts/release.py --risk auto
  .venv/bin/python scripts/release.py --risk backend --tests tests/test_foo.py
  .venv/bin/python scripts/release.py --dry-run

High-risk changes are intentionally refused: use the documented strict release path.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.request import urlopen

if __package__:
    from .release_config import (
        API_BEHAVIOR_TERMS, BACKEND_SMOKE_TESTS, BROWSER_HINTS, BROWSER_PORT, BROWSER_READY_SECONDS,
        CHROME_BINARY, DEFAULT_BROWSER, FRONTEND_SUFFIXES, HIGH_RISK_PATHS, HIGH_RISK_PREFIXES,
        HIGH_RISK_TERMS, LOCAL_PYTHON, PROJECT_ROOT, PUBLIC_BASE, RELEASE_TOOL_PATHS, REMOTE_ROOT, SSH_OPTIONS, SSH_TARGET, TEST_HINTS,
    )
else:  # Direct execution: python scripts/release.py
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from scripts.release_config import (
        API_BEHAVIOR_TERMS, BACKEND_SMOKE_TESTS, BROWSER_HINTS, BROWSER_PORT, BROWSER_READY_SECONDS,
        CHROME_BINARY, DEFAULT_BROWSER, FRONTEND_SUFFIXES, HIGH_RISK_PATHS, HIGH_RISK_PREFIXES,
        HIGH_RISK_TERMS, LOCAL_PYTHON, PROJECT_ROOT, PUBLIC_BASE, RELEASE_TOOL_PATHS, REMOTE_ROOT, SSH_OPTIONS, SSH_TARGET, TEST_HINTS,
    )

REMOTE_HELPER = f"{REMOTE_ROOT}/scripts/release_remote.py"
REMOTE_RSYNC = "--rsync-path=sudo -n rsync"


def run(args, *, cwd=PROJECT_ROOT, capture=False, timeout=None, env=None, stdin=None):
    result = subprocess.run(args, cwd=cwd, text=stdin is None, input=stdin, check=True,
                            stdout=subprocess.PIPE if capture else None, timeout=timeout, env=env)
    return result.stdout.strip() if capture else None


def output(*args, cwd=PROJECT_ROOT):
    return run(args, cwd=cwd, capture=True)


def as_root(command: str) -> str:
    """The VPS login is unprivileged; elevate the whole compound command."""
    return "sudo -n sh -c " + shlex.quote(command)


def ssh(command: str, *, capture=False, timeout=30):
    return run(("ssh", *SSH_OPTIONS, SSH_TARGET, as_root(command)), capture=capture, timeout=timeout)


def sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha_file(path: Path) -> str:
    return sha_bytes(path.read_bytes())


def slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return value[:36] or "release"


def tracked_changes(base: str):
    names = set(filter(None, output("git", "diff", "--name-only", f"{base}..HEAD").splitlines()))
    names.update(filter(None, output("git", "diff", "--name-only").splitlines()))
    names.update(filter(None, output("git", "diff", "--cached", "--name-only").splitlines()))
    return sorted(names)


def relevant_runtime_files(changed):
    return [name for name in changed if name == "app" or name.startswith("app/")]


def deployed_base(explicit=None):
    if explicit:
        return output("git", "rev-parse", explicit + "^{commit}")
    remote_complete = ssh("python3 - <<'PY'\nimport glob,json,os\nfiles=glob.glob('/opt/shelly/releases/*/complete.json')\nprint(json.load(open(max(files,key=os.path.getmtime)))['commit'] if files else '')\nPY", capture=True)
    if re.fullmatch(r"[0-9a-f]{7,40}", remote_complete or ""):
        try:
            return output("git", "rev-parse", remote_complete + "^{commit}")
        except subprocess.CalledProcessError:
            pass
    # Old manual releases may retain incomplete commit metadata. Find the newest
    # ancestor whose tracked app tree equals the live source; source content stays remote.
    remote_hashes = json.loads(ssh(
        "cd /opt/shelly && python3 - <<'PY'\n"
        "import hashlib,json,subprocess\n"
        "names=subprocess.check_output(['find','app','-type','f'],text=True).splitlines()\n"
        "print(json.dumps({n:hashlib.sha256(open(n,'rb').read()).hexdigest() for n in names if '__pycache__' not in n}))\n"
        "PY", capture=True))
    commits = output("git", "rev-list", "--first-parent", "HEAD", "--max-count=80").splitlines()
    for commit in commits:
        names = output("git", "ls-tree", "-r", "--name-only", commit, "--", "app").splitlines()
        if set(names) != set(remote_hashes):
            continue
        matches = True
        for name in names:
            blob = subprocess.check_output(("git", "show", f"{commit}:{name}"), cwd=PROJECT_ROOT)
            if sha_bytes(blob) != remote_hashes[name]:
                matches = False
                break
        if matches:
            return commit
    raise RuntimeError("Could not match production source to a local commit; pass --base explicitly")


def classify(changed, runtime_files, requested, diff_text=""):
    detected = "backend"
    added_lines = "\n".join(line[1:] for line in diff_text.splitlines() if line.startswith("+") and not line.startswith("+++"))
    changed_lines = "\n".join(line[1:] for line in diff_text.splitlines()
                              if line[:1] in "+-" and not line.startswith(("+++", "---")))
    if runtime_files and all(name.startswith("app/static/") and name.endswith(FRONTEND_SUFFIXES) for name in runtime_files):
        detected = "frontend" if not any(term in changed_lines.lower() for term in API_BEHAVIOR_TERMS) else "backend"
    if (any(name in HIGH_RISK_PATHS or name.startswith(HIGH_RISK_PREFIXES) for name in changed)
            or any(term in changed_lines.lower() for term in HIGH_RISK_TERMS)):
        detected = "high"
    risk = detected if requested == "auto" else requested
    order = {"frontend": 0, "backend": 1, "high": 2}
    if order[risk] < order[detected]:
        raise RuntimeError(f"Requested risk {risk} is lower than detected risk {detected}")
    if risk == "high":
        raise RuntimeError("High-risk change detected. Use the strict documented release path; this fast tool will not deploy it.")
    return risk, detected


def pytest_targets(changed, explicit):
    if explicit:
        return list(dict.fromkeys(explicit))
    selected = []
    joined = "\n".join(changed)
    for needles, tests in TEST_HINTS:
        if any(needle in joined for needle in needles):
            selected.extend(tests)
    return list(dict.fromkeys(selected or BACKEND_SMOKE_TESTS))


def browser_target(changed, risk, explicit, skip):
    if skip:
        return None
    if explicit:
        return explicit
    joined = "\n".join(changed)
    for needles, browser in BROWSER_HINTS:
        if any(needle in joined for needle in needles):
            return browser
    return DEFAULT_BROWSER[risk]


def validate_schema_diff(base: str, new_tables, altered_tables):
    """Require declared tables to be touched by added app/db.py lines in this release diff."""
    db_diff = output("git", "diff", "--unified=0", f"{base}..HEAD", "--", "app/db.py").lower()
    added = "\n".join(line[1:] for line in db_diff.splitlines()
                      if line.startswith("+") and not line.startswith("+++"))
    for table in new_tables:
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table) or f"create table if not exists {table} " not in added:
            raise RuntimeError(f"Table {table} is not created by app/db.py in this diff")
    for table in altered_tables:
        if (not re.fullmatch(r"[a-z_][a-z0-9_]*", table) or not re.search(rf"\b{re.escape(table)}\b", added)
                or "alter table" not in added):
            raise RuntimeError(f"Table {table} is not altered by app/db.py in this diff")


def ensure_no_release_tooling(changed):
    tooling = sorted(set(changed) & set(RELEASE_TOOL_PATHS))
    if tooling:
        raise RuntimeError("Release tooling changed; deploy it via the strict documented path: " + ", ".join(tooling))


def local_gates(base, risk, changed, tests, browser):
    begun = time.monotonic()
    run(("git", "diff", "--check", f"{base}..HEAD"))
    for name in (item for item in changed if item.endswith((".js", ".mjs")) and (PROJECT_ROOT / item).is_file()):
        run(("node", "--check", name))
    run(("node", "--test", "tests/production-period.test.mjs"), timeout=60)
    if risk in ("backend", "additive"):
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "DISABLE_COLLECTOR": "true",
               "DISABLE_TELEGRAM_RECEIVER": "true", "SHELLY_WORKFLOW_ENABLED": "false",
               "SHELLY_WORKFLOW_POSTING": "false"}
        run((str(LOCAL_PYTHON), "-m", "pytest", *tests, "-q", "-W", "error", "-p", "no:cacheprovider"), env=env, timeout=240)
    if browser:
        with browser_session(browser):
            run((str(LOCAL_PYTHON), browser), timeout=240)
    return round(time.monotonic() - begun, 2)


def browser_listening():
    try:
        with urlopen(f"http://127.0.0.1:{BROWSER_PORT}/json/version", timeout=1) as response:
            return response.status == 200
    except OSError:
        return False


def stop_process(process):
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


@contextmanager
def headless_browser():
    """Reuse a debugger already on BROWSER_PORT; otherwise own a headless Chrome for this block."""
    if browser_listening():
        yield
        return
    if not CHROME_BINARY.is_file():
        raise RuntimeError(f"Chrome not found at {CHROME_BINARY}; browser suites need it")
    with tempfile.TemporaryDirectory(prefix="shelly-release-chrome-") as profile:
        chrome = subprocess.Popen((str(CHROME_BINARY), "--headless=new", f"--remote-debugging-port={BROWSER_PORT}",
                                   f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check"),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + BROWSER_READY_SECONDS
            while not browser_listening():
                if chrome.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError(f"Headless Chrome did not start on :{BROWSER_PORT}")
                time.sleep(0.2)
            yield
        finally:
            stop_process(chrome)


def browser_session(browser):
    """Headless Chrome only for suites that connect over CDP."""
    script = PROJECT_ROOT / browser.replace("run-", "").replace(".py", ".mjs")
    needs_cdp = script.is_file() and "puppeteer.connect" in script.read_text()
    return headless_browser() if needs_cdp else nullcontext()


def remote_baseline():
    code = r'''set -eu
cd /opt/shelly
image=$(docker inspect -f '{{.Image}}' suryakita-shelly)
health=$(docker inspect -f '{{.State.Health.Status}}' suryakita-shelly)
flags=$(docker inspect suryakita-shelly --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^SHELLY_WORKFLOW_(ENABLED|POSTING)=' | sort | tr '\n' ';')
printf '{"image":"%s","health":"%s","flags":"%s"}\n' "$image" "$health" "$flags"
'''
    return json.loads(ssh(code, capture=True))


def export_base_image(destination: Path):
    with destination.open("wb") as target:
        subprocess.run(("ssh", *SSH_OPTIONS, SSH_TARGET, as_root("docker image save suryakita-shelly:local")),
                       cwd=PROJECT_ROOT, stdout=target, check=True, timeout=180)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def add_tar(archive, name, data, stamp):
    member = tarfile.TarInfo(name)
    member.size = len(data)
    member.mtime = stamp
    member.mode = 0o644
    archive.addfile(member, io.BytesIO(data))


def build_overlay(base_tar: Path, output_tar: Path, image_id: str, tag: str, files, commit: str):
    stamp = int(time.time())
    with tarfile.open(base_tar) as base:
        index = json.load(base.extractfile("index.json"))
        descriptor = index["manifests"][0]
        if descriptor["digest"] != image_id:
            raise RuntimeError("Downloaded base image does not match live image")
        candidate = json.load(base.extractfile("blobs/sha256/" + descriptor["digest"].split(":")[1]))
        if candidate.get("mediaType") == "application/vnd.oci.image.index.v1+json":
            descriptor = next(item for item in candidate["manifests"] if item.get("platform", {}).get("architecture") == "amd64")
            candidate = json.load(base.extractfile("blobs/sha256/" + descriptor["digest"].split(":")[1]))
        base_manifest = candidate
        base_config = json.load(base.extractfile("blobs/sha256/" + base_manifest["config"]["digest"].split(":")[1]))
        if base_config["architecture"] != "amd64" or base_config["os"] != "linux" or base_config["config"]["User"] != "10001:10001":
            raise RuntimeError("Unexpected production image configuration")
        layer = io.BytesIO()
        with tarfile.open(fileobj=layer, mode="w") as archive:
            for name in files:
                content = (PROJECT_ROOT / name).read_bytes()
                member = tarfile.TarInfo('/app/' + name)
                member.size = len(content)
                member.mode = 0o644
                member.uid = member.gid = 10001
                member.mtime = stamp
                archive.addfile(member, io.BytesIO(content))
        raw = layer.getvalue()
        compressed = gzip.compress(raw, mtime=0)
        config = copy.deepcopy(base_config)
        config["rootfs"]["diff_ids"].append("sha256:" + sha_bytes(raw))
        config.setdefault("history", []).append({"created_by": "code-only automated release " + commit})
        if config["config"] != base_config["config"]:
            raise RuntimeError("Runtime image configuration changed")
        config_bytes = encoded(config)
        image = copy.deepcopy(base_manifest)
        image["config"] = {**image["config"], "digest": "sha256:" + sha_bytes(config_bytes), "size": len(config_bytes)}
        image["layers"].append({"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                                "digest": "sha256:" + sha_bytes(compressed), "size": len(compressed)})
        image.pop("annotations", None)
        image_bytes = encoded(image)
        candidate_id = "sha256:" + sha_bytes(image_bytes)
        with tarfile.open(output_tar, "w") as target:
            for item in base_manifest["layers"]:
                name = "blobs/sha256/" + item["digest"].split(":")[1]
                data = base.extractfile(name).read()
                if sha_bytes(data) != item["digest"].split(":")[1]:
                    raise RuntimeError("Base image blob hash mismatch")
                add_tar(target, name, data, stamp)
            for value in (compressed, config_bytes, image_bytes):
                add_tar(target, "blobs/sha256/" + sha_bytes(value), value, stamp)
            add_tar(target, "oci-layout", encoded({"imageLayoutVersion": "1.0.0"}), stamp)
            add_tar(target, "index.json", encoded({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [{"mediaType": image["mediaType"], "digest": candidate_id, "size": len(image_bytes),
                               "platform": {"architecture": "amd64", "os": "linux"},
                               "annotations": {"io.containerd.image.name": "docker.io/library/" + tag,
                                               "org.opencontainers.image.ref.name": tag.split(":", 1)[1]}}]}), stamp)
    return candidate_id


def upload_release(stage: Path, release_id: str):
    remote = f"{REMOTE_ROOT}/releases/{release_id}"
    ssh(f"set -eu; umask 077; test ! -e {shlex.quote(remote)}; mkdir -p {shlex.quote(remote)}/candidate {shlex.quote(REMOTE_ROOT + '/scripts')}")
    transport = "ssh " + " ".join(shlex.quote(item) for item in SSH_OPTIONS)
    run(("rsync", "-az", REMOTE_RSYNC, "--chmod=Fu=rw,Fgo=,Du=rwx,Dgo=", "-e", transport, str(stage) + "/", f"{SSH_TARGET}:{remote}/"), timeout=180)
    helper = str(PROJECT_ROOT / "scripts/release_remote.py")
    run(("rsync", "-az", REMOTE_RSYNC, "--chmod=Fu=rwx,Fgo=,Du=rwx,Dgo=", "-e", transport, helper,
         f"{SSH_TARGET}:{REMOTE_HELPER}"), timeout=60)
    run(("rsync", "-az", REMOTE_RSYNC, "--chmod=Fu=rwx,Fgo=,Du=rwx,Dgo=", "-e", transport, helper,
         f"{SSH_TARGET}:{remote}/release_remote.py"), timeout=60)
    ssh(f"docker load -i {shlex.quote(remote + '/candidate-image.tar')} >/dev/null", timeout=180)


def remote_action(action, release_id, timeout=90):
    """Run remotely as a detached, reconnectable job with durable status/log files."""
    job = f"{action}-{int(time.time())}-{os.getpid()}"
    job_dir = f"{REMOTE_ROOT}/releases/{release_id}/jobs/{job}"
    workload = (f"timeout {int(timeout)} python3 {shlex.quote(REMOTE_HELPER)} {shlex.quote(action)} "
                f"{shlex.quote(release_id)} > {shlex.quote(job_dir + '/log')} 2>&1; "
                f"code=$?; printf '%s\\n' \"$code\" > {shlex.quote(job_dir + '/status')}")
    launch = f"set -eu; mkdir -p {shlex.quote(job_dir)}; nohup sh -c {shlex.quote(workload)} </dev/null >/dev/null 2>&1 &"
    ssh(launch, timeout=20)
    deadline = time.monotonic() + timeout + 150
    # Extra grace keeps the client attached while a timed-out deploy performs its own recovery.
    while time.monotonic() < deadline:
        probe = ssh(f"if test -f {shlex.quote(job_dir + '/status')}; then echo DONE; "
                    f"cat {shlex.quote(job_dir + '/status')}; cat {shlex.quote(job_dir + '/log')}; "
                    "else echo RUNNING; fi", capture=True, timeout=20)
        if probe.startswith("DONE\n"):
            _, code, *lines = probe.splitlines()
            log = "\n".join(lines)
            if code != "0":
                raise RuntimeError(f"Remote {action} failed ({code}):\n{log}")
            return log
        time.sleep(1)
    raise TimeoutError(f"Remote {action} status timeout; inspect {job_dir}")


def live_smoke(manifest):
    with urlopen(PUBLIC_BASE + "/shelly/api/health", timeout=10) as response:
        if response.status != 200 or json.loads(response.read()) != {"status": "ok"}:
            raise RuntimeError("Public health check failed")
    for name, expected in manifest["files"].items():
        if not name.startswith("app/static/"):
            continue
        relative = name.removeprefix("app/static/")
        with urlopen(PUBLIC_BASE + "/shelly/static/" + relative, timeout=10) as response:
            actual = hashlib.sha256(response.read()).hexdigest()
        if actual != expected:
            raise RuntimeError("Live asset mismatch: " + name)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--risk", choices=("auto", "frontend", "backend"), default="auto")
    parser.add_argument("--name", help="Short release label; defaults to commit subject")
    parser.add_argument("--base", help="Git base commit; defaults to the deployed commit recorded on the VPS")
    parser.add_argument("--tests", action="append", default=[], help="Focused pytest path; repeatable")
    parser.add_argument("--browser", help="Disposable browser runner path")
    parser.add_argument("--skip-browser", action="store_true")
    parser.add_argument("--additive-schema", action="store_true",
                        help="User-approved release that adds runtime files and brand-new tables (see --new-table); runs the full test suite")
    parser.add_argument("--new-table", action="append", default=[],
                        help="Table this release creates (repeatable); must not exist live and is excluded from the schema-unchanged check")
    parser.add_argument("--altered-table", action="append", default=[],
                        help="Existing table that gains columns in this release (repeatable); excluded from the schema-unchanged check")
    parser.add_argument("--dry-run", action="store_true", help="Classify and print gates without running or deploying")
    parser.add_argument("--yes", action="store_true", help="Non-interactive acknowledgement of the release summary")
    return parser.parse_args()


def main():
    args = parse_args()
    if not LOCAL_PYTHON.is_file():
        raise RuntimeError("Project virtual environment is missing")
    if output("git", "branch", "--show-current") != "main":
        raise RuntimeError("Release tool only operates from main")
    if output("git", "status", "--porcelain"):
        raise RuntimeError("Working tree must be clean; commit the intended release first")
    baseline = remote_baseline()
    if baseline["health"] != "healthy" or "SHELLY_WORKFLOW_POSTING=false" not in baseline["flags"]:
        raise RuntimeError("Production baseline is not healthy or stock posting is not safely disabled")
    base = deployed_base(args.base)
    changed = tracked_changes(base)
    ensure_no_release_tooling(changed)
    runtime_files = relevant_runtime_files(changed)
    if not runtime_files:
        summary = {"status": "no_runtime_changes", "base": base,
                   "head": output("git", "rev-parse", "HEAD"), "changed": changed}
        print(json.dumps(summary, indent=2))
        return
    missing = [name for name in runtime_files if not (PROJECT_ROOT / name).is_file()]
    added = [name for name in runtime_files if subprocess.run(
        ("git", "cat-file", "-e", f"{base}:{name}"), cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode]
    if missing or (added and not args.additive_schema):
        raise RuntimeError("Fast releases do not support added/deleted runtime files: " + ", ".join(sorted(set(missing + added))))
    if (args.new_table or args.altered_table) and not args.additive_schema:
        raise RuntimeError("--new-table/--altered-table require --additive-schema")
    if args.additive_schema:
        validate_schema_diff(base, args.new_table, args.altered_table)
        risk, detected = "additive", "high"
        tests, browser = ["tests"], browser_target(runtime_files, "frontend", args.browser, args.skip_browser)
    else:
        diff_text = output("git", "diff", "--unified=0", f"{base}..HEAD", "--", *runtime_files)
        risk, detected = classify(changed, runtime_files, args.risk, diff_text)
        tests = pytest_targets(runtime_files, args.tests) if risk == "backend" else []
        browser = browser_target(runtime_files, risk, args.browser, args.skip_browser)
    commit = output("git", "rev-parse", "HEAD")
    subject = output("git", "log", "-1", "--format=%s")
    release_id = f"{slug(args.name or subject)}-{commit[:7]}-{time.strftime('%Y%m%d-%H%M%S')}"
    summary = {"release": release_id, "commit": commit, "base": base, "risk": risk,
               "detected_risk": detected, "files": runtime_files, "tests": tests, "browser": browser,
               "production_image": baseline["image"]}
    print(json.dumps(summary, indent=2))
    if args.dry_run:
        return
    if not args.yes and not sys.stdin.isatty():
        raise RuntimeError("Non-interactive release requires --yes")
    if not args.yes and input("Deploy this release after gates pass? [y/N] ").strip().lower() != "y":
        raise RuntimeError("Release cancelled")
    gate_seconds = local_gates(base, risk, runtime_files, tests, browser)
    cache = PROJECT_ROOT / "private/release-cache"
    cache.mkdir(parents=True, exist_ok=True)
    base_tar = cache / (baseline["image"].removeprefix("sha256:") + ".tar")
    if not base_tar.is_file():
        export_base_image(base_tar)
    with tempfile.TemporaryDirectory(prefix="shelly-release-") as temporary:
        stage = Path(temporary)
        candidate_tar = stage / "candidate-image.tar"
        tag = "suryakita-shelly:" + release_id
        candidate_id = build_overlay(base_tar, candidate_tar, baseline["image"], tag, runtime_files, commit)
        candidate_cache = cache / (candidate_id.removeprefix("sha256:") + ".tar")
        manifest = {**summary, "release_id": release_id, "candidate_image": candidate_id,
                    "base_image": baseline["image"], "candidate_tag": tag,
                    "rollback_tag": tag + "-previous",
                    "files": {name: sha_file(PROJECT_ROOT / name) for name in runtime_files},
                    "added_files": sorted(added), "new_tables": sorted(args.new_table),
                    "altered_tables": sorted(args.altered_table),
                    "release_helper": sha_file(PROJECT_ROOT / "scripts/release_remote.py"),
                    "archive_sha256": sha_file(candidate_tar), "gate_seconds": gate_seconds}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2))
        for name in runtime_files:
            destination = stage / "candidate" / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(PROJECT_ROOT / name, destination)
        upload_release(stage, release_id)
        shutil.copy2(candidate_tar, candidate_cache)
        for cached in cache.glob("*.tar"):
            if cached not in {base_tar, candidate_cache}:
                cached.unlink()
    print(remote_action("prepare", release_id, timeout=120))
    print(remote_action("deploy", release_id, timeout=600))
    print(remote_action("verify", release_id, timeout=90))
    live_smoke(manifest)
    print(remote_action("cleanup", release_id, timeout=120))
    if base_tar != candidate_cache and base_tar.exists():
        base_tar.unlink()
    evidence = PROJECT_ROOT / "private" / release_id
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "summary.json").write_text(json.dumps({**manifest, "live_smoke": True, "completed": True}, indent=2))
    print(json.dumps({"released": release_id, "image": candidate_id, "gate_seconds": gate_seconds,
                      "live_smoke": True, "rollback": f"{REMOTE_ROOT}/releases/{release_id}/rollback-code.sh"}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (subprocess.CalledProcessError, RuntimeError, TimeoutError) as error:
        print(f"release failed: {error}", file=sys.stderr)
        raise SystemExit(1)
