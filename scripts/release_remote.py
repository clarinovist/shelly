#!/usr/bin/env python3
"""Remote half of the Shelly release tool. Runs only on the verified Shelly VPS."""

from __future__ import annotations

from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from urllib.request import urlopen

ROOT = Path("/opt/shelly")
RELEASES = ROOT / "releases"
DEPLOY_FILES = ("Dockerfile", "compose.yaml", "requirements.lock", "requirements.txt", "requirements-dev.txt", ".dockerignore")
PROTECTED = (
    "settings", "users", "production_config", "production_operators", "production_workers",
    "production_hours", "production_audit", "production_shift_schedules", "production_items",
    "production_record_items", "production_catalog_audit", "production_reporter_workers",
    "telegram_owners", "owner_audit", "production_shift_entries", "production_entry_items",
    "production_entry_audit",
)
EXPECTED_HOST = "SekolahDesain"
os.umask(0o077)


def output(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


def run(*args: str, **kwargs) -> None:
    subprocess.run(args, check=True, **kwargs)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def digest(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def release_dir(release_id: str) -> Path:
    if not release_id or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-" for char in release_id):
        raise RuntimeError("Invalid release identity")
    path = RELEASES / release_id
    if not path.is_dir():
        raise RuntimeError("Release directory is missing")
    return path


def load(path: Path, name: str):
    return json.loads((path / name).read_text())


def write(path: Path, name: str, value) -> None:
    (path / name).write_text(json.dumps(value, indent=2))


def container_info():
    ids = output("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project=shelly",
                 "--filter", "label=com.docker.compose.service=shelly").split()
    if len(ids) != 1:
        raise RuntimeError("Expected exactly one Shelly container")
    return json.loads(output("docker", "inspect", ids[0]))[0]


def runtime():
    current = container_info()
    environment = dict(item.split("=", 1) for item in current["Config"]["Env"])
    return {
        "image": current["Image"], "user": current["Config"]["User"], "env_hash": digest(environment),
        "flags": {key: environment.get(key) for key in ("SHELLY_WORKFLOW_ENABLED", "SHELLY_WORKFLOW_POSTING")},
    }


def other_services():
    ids = output("docker", "ps", "-aq").split()
    return {
        item["Name"]: {"image": item["Image"], "started": item["State"]["StartedAt"], "status": item["State"]["Status"]}
        for item in json.loads(output("docker", "inspect", *ids)) if item["Name"] != "/suryakita-shelly"
    }


def schema_ignored(manifest):
    """Tables an additive release may create (new_tables) or add columns to (altered_tables)."""
    return tuple(manifest.get("new_tables", ())) + tuple(manifest.get("altered_tables", ()))


def state_for(manifest):
    """Every snapshot in one release must use the same ignore set, or before/after digests can never match."""
    return database_state(schema_ignored(manifest))


def database_state(ignore_tables=()):
    """Snapshot of protected data and schema. ignore_tables excludes tables an additive release creates."""
    ignored = tuple(ignore_tables)
    marks = ",".join("?" * len(ignored))
    with closing(sqlite3.connect(f"file:{ROOT}/data/shelly.sqlite3?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        connection.execute("BEGIN")
        names = [row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        tables = [name for name in names if name in PROTECTED or name.startswith("workflow_")]
        return {
            "tables": {name: digest(list(connection.execute(
                'SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY rowid'))) for name in tables},
            "table_count": len(names),
            "schema": digest(list(connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
                + (f" AND tbl_name NOT IN ({marks})" if ignored else "") + " ORDER BY type,name", ignored))),
            "source": {str(item.relative_to(ROOT)): sha(item) for item in sorted((ROOT / "app").rglob("*"))
                       if item.is_file() and "__pycache__" not in item.parts},
            "env": sha(ROOT / ".env"),
            "deploy": {name: sha(ROOT / name) for name in DEPLOY_FILES},
            "quick": connection.execute("PRAGMA quick_check").fetchone()[0],
            "fk": len(connection.execute("PRAGMA foreign_key_check").fetchall()),
            "pending_sessions": connection.execute(
                "SELECT COUNT(*) FROM telegram_sessions WHERE expires>?", (time.time(),)).fetchone()[0],
            "pending_outbox": connection.execute(
                "SELECT COUNT(*) FROM telegram_outbox WHERE sent IS NULL AND attempts<5").fetchone()[0],
        }


def image_source(image: str):
    code = ("import hashlib,json;from pathlib import Path;"
            "print(json.dumps({str(p):hashlib.sha256(p.read_bytes()).hexdigest() "
            "for p in Path('app').rglob('*') if p.is_file() and '__pycache__' not in p.parts}))")
    return json.loads(output("docker", "run", "--rm", "--network", "none", "--read-only", image,
                             "python", "-B", "-c", code))


def healthy() -> None:
    for _ in range(60):
        try:
            with urlopen("http://127.0.0.1:8092/shelly/api/health", timeout=3) as response:
                state = container_info()["State"]
                if response.status == 200 and state.get("Health", {}).get("Status") == "healthy":
                    return
        except OSError:
            pass
        time.sleep(1)
    raise RuntimeError("Shelly health timeout")


def safe_copy(source: Path, destination: Path, suffix: str) -> None:
    temporary = destination.with_name(destination.name + "." + suffix)
    if temporary.exists():
        raise RuntimeError(f"Temporary path already exists: {temporary}")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, temporary)
    temporary.chmod(0o644)
    temporary.replace(destination)


def start(image: str) -> None:
    run("docker", "tag", image, "suryakita-shelly:local")
    run("docker", "compose", "up", "-d", "--no-build", "--pull", "never", "--no-deps", "shelly", cwd=ROOT)


def backup(path: Path) -> None:
    if path.exists():
        raise RuntimeError(f"Backup already exists: {path}")
    with closing(sqlite3.connect(f"file:{ROOT}/data/shelly.sqlite3?mode=ro", uri=True)) as source, closing(sqlite3.connect(path)) as target:
        source.backup(target)
        if target.execute("PRAGMA quick_check").fetchone()[0] != "ok" or target.execute("PRAGMA foreign_key_check").fetchall():
            raise RuntimeError("Backup integrity check failed")
    path.chmod(0o400)


def unchanged(before, after, keys) -> None:
    for key in keys:
        if before[key] != after[key]:
            raise RuntimeError("Concurrent or unexpected change: " + key)


def install_source(path: Path, manifest) -> None:
    for name in manifest["files"]:
        safe_copy(path / "candidate" / name, ROOT / name, manifest["release_id"])


def restore_source(path: Path, manifest) -> None:
    added = set(manifest.get("added_files", ()))
    for name in manifest["files"]:
        if name in added:
            (ROOT / name).unlink(missing_ok=True)
            continue
        safe_copy(path / "previous" / name, ROOT / name, manifest["release_id"] + "-rollback")


def write_rollback(path: Path, release_id: str) -> None:
    script = path / "rollback-code.sh"
    script.write_text("#!/bin/sh\nset -eu\npython3 " + str(path / "release_remote.py") + " rollback " + release_id + "\n")
    script.chmod(0o700)
    run("sh", "-n", str(script))


def prepare(release_id: str):
    path = release_dir(release_id)
    manifest = load(path, "manifest.json")
    if manifest["release_id"] != release_id:
        raise RuntimeError("Release manifest identity mismatch")
    healthy()
    current = runtime()
    if current["image"] != manifest["base_image"]:
        raise RuntimeError("Production image changed since package preparation")
    before = state_for(manifest)
    if before["quick"] != "ok" or before["fk"]:
        raise RuntimeError("Live database integrity check failed")
    if before["pending_sessions"] or before["pending_outbox"]:
        raise RuntimeError("Telegram work is pending; retry release later")
    if before["source"] != image_source(manifest["base_image"]):
        raise RuntimeError("Live source does not match the running image")
    expected_source = {**before["source"], **manifest["files"]}
    if output("docker", "image", "inspect", manifest["candidate_tag"], "--format", "{{.Id}}") != manifest["candidate_image"]:
        raise RuntimeError("Candidate image identity mismatch")
    if image_source(manifest["candidate_image"]) != expected_source:
        raise RuntimeError("Candidate image source mismatch")
    existing = {row[0] for row in sqlite3.connect(f"file:{ROOT}/data/shelly.sqlite3?mode=ro", uri=True).execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    missing_altered = set(manifest.get("altered_tables", ())) - existing
    if missing_altered:
        raise RuntimeError("Altered table is missing live: " + ", ".join(sorted(missing_altered)))
    if existing & set(manifest.get("new_tables", ())):
        raise RuntimeError("An additive table already exists: " + ", ".join(sorted(existing & set(manifest["new_tables"]))))
    added = set(manifest.get("added_files", ()))
    for name, expected in manifest["files"].items():
        if sha(path / "candidate" / name) != expected:
            raise RuntimeError("Candidate hash mismatch: " + name)
        live = ROOT / name
        if name in added:
            if live.exists():
                raise RuntimeError("Added file already exists live: " + name)
            continue
        if not live.is_file():
            raise RuntimeError("Live source missing: " + name)
        destination = path / "previous" / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(live, destination)
    write(path, "before.json", before)
    write(path, "before-runtime.json", current)
    write(path, "other-services.json", other_services())
    shutil.copy2(ROOT / ".env", path / "before.env")
    (path / "before.env").chmod(0o400)
    backup(path / "before.sqlite3")
    run("docker", "tag", manifest["base_image"], manifest["rollback_tag"])
    write_rollback(path, release_id)
    write(path, "prepare.json", {"ok": True, "time": time.time(), "tables": before["table_count"]})
    print(json.dumps({"prepared": release_id, "tables": before["table_count"]}))


def deploy(release_id: str):
    path = release_dir(release_id)
    manifest = load(path, "manifest.json")
    before = load(path, "before.json")
    current = state_for(manifest)
    unchanged(before, current, ("tables", "schema", "source", "env", "deploy"))
    if runtime() != load(path, "before-runtime.json"):
        raise RuntimeError("Runtime changed after preparation")
    if current["pending_sessions"] or current["pending_outbox"]:
        raise RuntimeError("Telegram work is pending; retry release later")
    if other_services() != load(path, "other-services.json"):
        raise RuntimeError("Another service changed after preparation")
    begun = time.time()
    try:
        run("docker", "compose", "stop", "-t", "30", "shelly", cwd=ROOT)
        stopped = state_for(manifest)
        unchanged(current, stopped, ("tables", "schema", "source", "env", "deploy"))
    except BaseException:
        start(manifest["base_image"])
        healthy()
        raise
    write(path, "stopped.json", stopped)
    try:
        install_source(path, manifest)
        start(manifest["candidate_image"])
        healthy()
        after = state_for(manifest)
        if after["quick"] != "ok" or after["fk"]:
            raise RuntimeError("Post-cutover database integrity check failed")
        unchanged(stopped, after, ("tables", "schema", "env", "deploy"))
        if after["source"] != {**stopped["source"], **manifest["files"]}:
            raise RuntimeError("Deployed source mismatch")
        live = container_info()
        if live["Image"] != manifest["candidate_image"] or live["RestartCount"] != 0:
            raise RuntimeError("Candidate runtime mismatch")
        if runtime()["flags"] != {"SHELLY_WORKFLOW_ENABLED": "true", "SHELLY_WORKFLOW_POSTING": "false"}:
            raise RuntimeError("Workflow flags changed")
    except BaseException:
        restore_source(path, manifest)
        start(manifest["base_image"])
        healthy()
        raise
    write(path, "after.json", after)
    result = {"commit": manifest["commit"], "risk": manifest["risk"], "image": manifest["candidate_image"],
              "rollback_image": manifest["base_image"], "healthy": True,
              "seconds": round(time.time() - begun, 2), "tables": after["table_count"],
              "schema_data_env_deploy_unchanged": True, "posting": False}
    write(path, "complete.json", result)
    print(json.dumps(result))


def verify(release_id: str):
    path = release_dir(release_id)
    manifest = load(path, "manifest.json")
    stopped = load(path, "stopped.json")
    now = state_for(manifest)
    if now["quick"] != "ok" or now["fk"]:
        raise RuntimeError("Post-cutover database integrity check failed")
    unchanged(stopped, now, ("tables", "schema", "env", "deploy"))
    if now["source"] != {**stopped["source"], **manifest["files"]}:
        raise RuntimeError("Live source mismatch")
    healthy()
    current = container_info()
    if current["Image"] != manifest["candidate_image"] or current["RestartCount"] != 0:
        raise RuntimeError("Live runtime does not match candidate")
    log = subprocess.run(("docker", "logs", "--since", "10m", "suryakita-shelly"), text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=True).stdout
    errors = [line for line in log.splitlines() if any(
        word in line for word in ("Traceback", "ERROR", "CRITICAL", "Collector maintenance failed"))]
    if errors:
        raise RuntimeError("Runtime logs contain errors")
    result = {"healthy": True, "image": current["Image"], "restart_count": current["RestartCount"],
              "tables": now["table_count"], "logs_clean": True, "flags": runtime()["flags"]}
    write(path, "verify.json", result)
    print(json.dumps(result))


def rollback(release_id: str):
    path = release_dir(release_id)
    manifest = load(path, "manifest.json")
    current = container_info()["Image"]
    if current != manifest["candidate_image"]:
        raise RuntimeError("Refusing rollback from an unexpected runtime")
    state = state_for(manifest)
    if state["pending_sessions"] or state["pending_outbox"]:
        raise RuntimeError("Telegram work is pending; retry rollback later")
    run("docker", "compose", "stop", "-t", "30", "shelly", cwd=ROOT)
    stopped = state_for(manifest)
    try:
        unchanged(state, stopped, ("tables", "schema", "source", "env", "deploy"))
        restore_source(path, manifest)
        start(manifest["base_image"])
        healthy()
        after = state_for(manifest)
        unchanged(stopped, after, ("tables", "schema", "env", "deploy"))
        expected = dict(stopped["source"])
        for name in manifest["files"]:
            if name in manifest.get("added_files", ()):
                expected.pop(name, None)
            else:
                expected[name] = sha(path / "previous" / name)
        if after["source"] != expected:
            raise RuntimeError("Rollback source mismatch")
    except BaseException:
        install_source(path, manifest)
        start(manifest["candidate_image"])
        healthy()
        raise
    print(json.dumps({"rolled_back": release_id, "image": manifest["base_image"], "database_retained": True}))


def cleanup(release_id: str):
    path = release_dir(release_id)
    manifest = load(path, "manifest.json")
    current = container_info()
    if current["Image"] != manifest["candidate_image"] or current["State"].get("Health", {}).get("Status") != "healthy":
        raise RuntimeError("Refusing cleanup before candidate is healthy")
    if not (path / "rollback-code.sh").is_file():
        raise RuntimeError("Rollback script missing")
    if output("docker", "image", "inspect", manifest["rollback_tag"], "--format", "{{.Id}}") != manifest["base_image"]:
        raise RuntimeError("Rollback image mismatch")
    # Validate every destructive cleanup precondition before removing anything.
    backups = sorted((ROOT / "data/backups").glob("shelly-*.sqlite3"))
    for item in backups:
        with closing(sqlite3.connect(f"file:{item}?mode=ro", uri=True)) as connection:
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok" or connection.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("Routine backup integrity check failed")
    keep_tags = {"suryakita-shelly:local", manifest["candidate_tag"], manifest["rollback_tag"]}
    tags = output("docker", "images", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}|{{.ID}}").splitlines()
    remove_tags = [line.split("|", 1)[0] for line in tags if line.startswith("suryakita-shelly:") and line.split("|", 1)[0] not in keep_tags]
    obsolete_ids = {line.split("|", 1)[1] for line in tags if line.startswith("suryakita-shelly:")} - {
        manifest["candidate_image"], manifest["base_image"]}
    # The release backup is the single rollback backup. Routine backup retention is
    # independent and keeps its newest valid daily snapshot.
    for temporary in (path / "candidate-image.tar", path / "cutover.sqlite3"):
        if temporary.exists():
            temporary.unlink()
    candidate_dir = path / "candidate"
    if candidate_dir.exists():
        shutil.rmtree(candidate_dir)
    for child in list(RELEASES.iterdir()):
        if child == path or child.name == "deploy-operation.lock":
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    for item in backups[:-1]:
        item.unlink()
    if remove_tags:
        run("docker", "image", "rm", *remove_tags)
    # Removing the last old tag can delete its image immediately. Re-read Docker
    # before deleting obsolete IDs so cleanup stays idempotent across engines.
    existing_ids = {line.split("|", 1)[1] for line in output(
        "docker", "images", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}|{{.ID}}").splitlines()}
    obsolete_ids.intersection_update(existing_ids)
    if obsolete_ids:
        run("docker", "image", "rm", *sorted(obsolete_ids))
    tags = output("docker", "images", "--no-trunc", "--format", "{{.Repository}}:{{.Tag}}|{{.ID}}").splitlines()
    image_ids = {line.split("|", 1)[1] for line in tags if line.startswith("suryakita-shelly:")}
    if image_ids != {manifest["candidate_image"], manifest["base_image"]}:
        raise RuntimeError("Shelly image retention mismatch")
    result = {"release": release_id, "active_image": manifest["candidate_image"],
              "rollback_image": manifest["base_image"], "unique_images": 2,
              "routine_backups": len(backups[-1:]), "completed": True}
    write(path, "cleanup.json", result)
    print(json.dumps(result))


def _terminate(*_):
    # timeout(1) sends SIGTERM; a raised BaseException lets deploy() restore source and restart the base image.
    raise SystemExit(143)


def main():
    signal.signal(signal.SIGTERM, _terminate)
    if socket.gethostname() != EXPECTED_HOST:
        raise RuntimeError("Refusing to operate on an unverified host")
    if len(sys.argv) != 3 or sys.argv[1] not in {"prepare", "deploy", "verify", "rollback", "cleanup"}:
        raise SystemExit("usage: release_remote.py prepare|deploy|verify|rollback|cleanup RELEASE_ID")
    action, release_id = sys.argv[1:]
    RELEASES.mkdir(mode=0o700, exist_ok=True)
    with (RELEASES / "deploy-operation.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        globals()[action](release_id)


if __name__ == "__main__":
    main()
