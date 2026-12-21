import importlib.util
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shelly_release_strict', ROOT / 'scripts/release_strict.py')
strict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strict)
release = strict.release

HEAD_ONLY = ['app/main.py', 'app/static/index.html']


def test_strict_selects_workspace_browser_by_default():
    assert strict.strict_browsers(HEAD_ONLY) == ['tests/run-workspace-browser.py']


def test_strict_skip_browser_with_reason_selects_no_suite():
    assert strict.strict_browsers(HEAD_ONLY, skip_reason='PWA head tags; pytest covers manifest') == []


@pytest.mark.parametrize('reason', ['', '   '])
def test_strict_skip_browser_requires_a_reason(reason):
    with pytest.raises(RuntimeError, match='--reason'):
        strict.strict_browsers(HEAD_ONLY, skip_reason=reason)


@pytest.mark.parametrize('ui_file', ['app/static/app.js', 'app/static/styles.css', 'tests/x.mjs'])
def test_strict_skip_browser_is_refused_for_js_or_css(ui_file):
    with pytest.raises(RuntimeError, match='JS/CSS'):
        strict.strict_browsers([*HEAD_ONLY, ui_file], skip_reason='just a tweak')


class FakeChrome:
    def __init__(self, args, **kwargs):
        self.args, self.terminated = args, False
        FakeChrome.started.append(self)

    def poll(self):
        return None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return 0


def test_headless_browser_reuses_an_existing_debugger(monkeypatch):
    FakeChrome.started = []
    monkeypatch.setattr(release, 'browser_listening', lambda: True)
    monkeypatch.setattr(release.subprocess, 'Popen', FakeChrome)
    with release.headless_browser():
        pass
    assert FakeChrome.started == []


def test_headless_browser_starts_and_stops_its_own_headless_chrome(monkeypatch, tmp_path):
    FakeChrome.started = []
    chrome_binary = tmp_path / 'chrome'
    chrome_binary.touch()
    monkeypatch.setattr(release, 'CHROME_BINARY', chrome_binary)
    answers = iter([False, False, True])
    monkeypatch.setattr(release, 'browser_listening', lambda: next(answers))
    monkeypatch.setattr(release.subprocess, 'Popen', FakeChrome)
    monkeypatch.setattr(release.time, 'sleep', lambda seconds: None)
    with release.headless_browser():
        assert not FakeChrome.started[0].terminated
    chrome = FakeChrome.started[0]
    assert '--headless=new' in chrome.args and chrome.terminated
