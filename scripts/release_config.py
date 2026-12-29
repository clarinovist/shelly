"""Configuration for the local, risk-based Shelly release tool."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SSH_TARGET = "biznet-sekolahdesain"
REMOTE_ROOT = "/opt/shelly"
PUBLIC_BASE = "https://suryakita.biz.id"
LOCAL_PYTHON = PROJECT_ROOT / ".venv/bin/python"
# Browser suites connect to Chrome over CDP; releases start it headless (no visible window).
CHROME_BINARY = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
BROWSER_PORT = 9223
BROWSER_READY_SECONDS = 15

SSH_OPTIONS = (
    "-o", "BatchMode=yes",
    "-o", "ConnectTimeout=10",
    "-o", "ServerAliveInterval=15",
    "-o", "ServerAliveCountMax=3",
)

# A focused default is deliberately broader than one module while remaining much
# faster than the full suite. --tests can override this for a known regression.
BACKEND_SMOKE_TESTS = (
    "tests/test_app.py",
    "tests/test_production.py",
    "tests/test_inventory_workspace.py",
    "tests/test_production_workflow_api.py",
    "tests/test_production_workflow_store.py",
)

DEFAULT_BROWSER = {
    "frontend": "tests/run-workspace-browser.py",
    "backend": "tests/run-production-workflow-browser.py",
}

TEST_HINTS = (
    (("production_workflow", "production_inventory", "production_openings", "production_goods"), (
        "tests/test_inventory_workspace.py",
        "tests/test_manpro_inventory.py",
        "tests/test_production_workflow_api.py",
        "tests/test_production_workflow_guards.py",
        "tests/test_production_workflow_integrity.py",
        "tests/test_production_workflow_models.py",
        "tests/test_production_workflow_store.py",
        "tests/test_telegram_inventory_bridge.py",
        "tests/test_gudang_adjustments.py",
        "tests/test_gudang_admin.py",
        "tests/test_gudang_auth.py",
        "tests/test_gudang_receipts.py",
        "tests/test_gudang_shipments.py",
        "tests/test_workflow_migration_v2.py",
    )),
    (("production_kiosk", "static/kiosk"), ("tests/test_production_kiosk.py",)),
    (("gudang", "migrate-workflow"), (
        "tests/test_gudang_adjustments.py",
        "tests/test_gudang_admin.py",
        "tests/test_gudang_auth.py",
        "tests/test_gudang_receipts.py",
        "tests/test_gudang_shipments.py",
        "tests/test_workflow_migration_v2.py",
    )),
    (("production", "telegram_"), (
        "tests/test_production.py",
        "tests/test_production_accumulation.py",
        "tests/test_production_items.py",
        "tests/test_production_shifts.py",
    )),
    (("collector", "daily_energy", "billing", "energy"), (
        "tests/test_app.py", "tests/test_billing.py", "tests/test_daily_energy.py", "tests/test_offline_alerts.py",
    )),
    (("security", "owners"), ("tests/test_app.py", "tests/test_owners.py", "tests/test_gudang_auth.py")),
    (("thermo",), ("tests/test_thermo.py",)),
)

BROWSER_HINTS = (
    (("production_workflow", "production_inventory", "production_openings", "production_goods"), "tests/run-production-workflow-browser.py"),
    (("production_kiosk", "static/kiosk"), "tests/run-production-kiosk-browser.py"),
    (("gudang",), "tests/run-gudang-browser.py"),
    (("daily_energy", "billing", "energy", "collector"), "tests/run-daily-energy-browser.py"),
    (("production", "telegram_"), "tests/run-production-browser.py"),
)

HIGH_RISK_PATHS = (
    "Dockerfile", "compose.yaml", "requirements.txt", "requirements.lock", "requirements-dev.txt",
    ".env.example", "app/main.py", "app/db.py", "app/security.py", "app/collector.py", "app/owners.py",
    "app/billing.py", "app/energy.py", "app/daily_energy.py", "app/production.py", "app/production_entries.py",
    "app/production_shifts.py", "app/production_workflow_schema.py", "app/production_workflow_posting.py",
    "app/production_batches.py", "app/thermo.py", "app/gudang.py", "app/gudang_api.py",
    "app/production_workflow_upgrade.py",
)
HIGH_RISK_PREFIXES = ("app/telegram_",)
HIGH_RISK_TERMS = (
    "migration", "migrate", "schema", "password", "secret", "token", "posting", "finalize(",
    "depends(security", "security.admin", "security.operations_writer", "csrf", "telegram_outbox",
)
API_BEHAVIOR_TERMS = ("api(", "fetch(", "method:'post'", 'method:"post"', "method:'put'", 'method:"put"',
                      "method:'delete'", 'method:"delete"')
FRONTEND_SUFFIXES = (".css", ".js", ".html")
RELEASE_TOOL_PATHS = ("scripts/release.py", "scripts/release_remote.py", "scripts/release_config.py")
