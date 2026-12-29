"""Status run Deploy: penolakan risiko tinggi bukan kegagalan, kegagalan lain tetap merah."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import release

ROOT = Path(__file__).resolve().parents[1]


def high_risk_message():
    with pytest.raises(RuntimeError) as refused:
        release.classify(['app/production_shifts.py'], ['app/production_shifts.py'], 'auto', '')
    return f'release failed: {refused.value}'


def run_script(tmp_path, message, *, code=1, event='push', mode='fast'):
    """Jalankan release.sh dengan alat rilis tiruan; summarizer tetap yang asli."""
    scripts = tmp_path / '.github/scripts'
    scripts.mkdir(parents=True)
    for name in ('release.sh', 'summarize-release.py'):
        shutil.copy2(ROOT / '.github/scripts' / name, scripts / name)
    python = tmp_path / '.venv/bin/python'
    python.parent.mkdir(parents=True)
    python.write_text('#!/usr/bin/env bash\n'
                      f'case "$1" in .github/*) exec "{sys.executable}" "$@" ;; esac\n'
                      'printf "%s\\n" "$FAKE_MESSAGE" >&2\nexit "$FAKE_CODE"\n')
    python.chmod(0o755)
    page = tmp_path / 'summary.md'
    env = {**os.environ, 'RUNNER_TEMP': str(tmp_path), 'GITHUB_STEP_SUMMARY': str(page), 'GITHUB_EVENT_NAME': event,
           'MODE': mode, 'DRY_RUN': 'true' if mode == 'strict' else 'false', 'BASE': 'HEAD',
           'FAKE_MESSAGE': message, 'FAKE_CODE': str(code)}
    result = subprocess.run(['bash', str(scripts / 'release.sh')], cwd=tmp_path, env=env,
                            capture_output=True, text=True, timeout=20)
    return result, page.read_text() if page.exists() else ''


def test_high_risk_push_is_green_and_says_it_is_not_deployed(tmp_path):
    result, page = run_script(tmp_path, high_risk_message())
    assert result.returncode == 0
    assert '::warning' in result.stdout and '::error' not in result.stdout
    for text in (result.stdout, page):
        assert 'Belum di-deploy' in text and 'strict' in text
    assert 'Deploy selesai' not in result.stdout + page


@pytest.mark.parametrize('message', [
    'release failed: Public health check failed',
    'release failed: Fast releases do not support added/deleted runtime files: app/x.py',
    'Traceback: High-risk change detected.',
])
def test_other_push_failures_stay_red(tmp_path, message):
    result, page = run_script(tmp_path, message)
    assert result.returncode == 1 and '::error' in result.stdout and 'Belum di-deploy' not in page


@pytest.mark.parametrize('options', [{'event': 'workflow_dispatch'}, {'mode': 'strict'}, {'code': 2}])
def test_refusal_stays_red_outside_the_automatic_fast_release(tmp_path, options):
    result, _ = run_script(tmp_path, high_risk_message(), **options)
    assert result.returncode == options.get('code', 1) and '::error' in result.stdout


def test_successful_release_is_unchanged(tmp_path):
    result, page = run_script(tmp_path, '{"status": "no_runtime_changes"}', code=0)
    assert result.returncode == 0 and 'tidak ada yang di-deploy' in page
