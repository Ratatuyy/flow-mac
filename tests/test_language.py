"""Language changes use their own setting and never translate file or account data."""
import ast
import base64
import os
import re
import string
import subprocess
import sys
from pathlib import Path

import pytest
from textual.widgets import Button

from flow import i18n, setup_view
from flow.db import Database
from flow.english import EN
from flow.help_view import topics
from flow.ui import FlowApp
from flow.web_language import asset


def test_language_catalog_matches_all_translated_templates():
    def fields(text):
        return [(name, spec, conversion) for _, name, spec, conversion in string.Formatter().parse(text)
                if name is not None]

    for ru, en in EN.items():
        assert en.strip() and not re.search('[А-Яа-яЁё]', en), ru
        assert fields(ru) == fields(en), ru
    for module in Path(i18n.__file__).parent.glob('*.py'):
        for node in ast.walk(ast.parse(module.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == '_t':
                assert isinstance(node.args[0], ast.Constant), (module, node.lineno)
                assert node.args[0].value in EN, (module, node.lineno)


def test_cli_language_survives_restart_and_preserves_first_run(tmp_path):
    env = dict(os.environ, HOME=str(tmp_path), FLOW_HOME=str(tmp_path / 'flow profile #1'))

    def cli(*args):
        return subprocess.check_output([sys.executable, '-m', 'flow', *args], env=env, text=True)

    assert cli('language').strip() == 'ru'
    cli('language', 'en')
    assert cli('language').strip() == 'en'
    assert not re.search('[А-Яа-яЁё]', cli('--help'))
    subprocess.run([sys.executable, '-c', """
from flow.setup_view import first_run
from flow.i18n import SWITCH
from flow.ui import FlowApp
from flow.help_view import topics
from flow.queue_view import column_layout
assert first_run() and SWITCH == 'Русский'
assert 'download' in next(topics())[0]
assert 'Speed' in str(column_layout(120))
"""], env=env, check=True)
    cli('language', 'ru')
    assert 'Показать справку' in cli('--help')


async def test_welcome_language_preserves_queue_and_settings(monkeypatch):
    monkeypatch.setattr(FlowApp, 'start_worker', lambda self: None)
    monkeypatch.setattr('flow.ui.remotes', lambda: [])
    monkeypatch.setattr(setup_view, 'check_tools', lambda: dict.fromkeys(['brew', *setup_view.PACKAGES], 'ok'))
    monkeypatch.setattr(setup_view, 'drive_names', lambda: [])
    monkeypatch.setattr(setup_view, 'mounted_volumes', lambda: [])
    monkeypatch.setenv('FLOW_OPEN_SETUP', '1')
    db = Database()
    job_id = db.add('cloud', 'cloud:Проверка.mp4', 'Проверка.mp4', '/tmp/example', {})
    original, prefs = db.get(job_id), db.setting('config')
    app = FlowApp()
    async with app.run_test(size=(64, 22)) as pilot:
        await pilot.pause()
        switch = app.screen.query_one('#setup-language', Button)
        assert str(switch.label) == 'English'
        assert app.screen.region.contains_region(switch.region)
        switch.press()
        await pilot.pause()
    assert app.return_value == 'language-setup'
    assert i18n.saved_language() == 'en'
    assert db.get(job_id) == original and db.setting('config') == prefs


def test_english_help_and_browser(monkeypatch):
    ru_count = len(list(topics()))
    monkeypatch.setattr(i18n, 'LANGUAGE', 'en')
    assert len(list(topics())) == ru_count
    for name in ('help-basic', 'help-brief', 'help'):
        assert 'Google Drive' in i18n.help_path(name).read_text()
    for name in ('watch.js', 'watch.html', 'player.html'):
        raw = Path(i18n.__file__).with_name(name).read_bytes()
        if name.endswith('.html'):
            mark = Path(i18n.__file__).with_name('mark.svg').read_bytes()
            uri = b'data:image/svg+xml;base64,' + base64.b64encode(mark)
            raw = raw.replace(b'{{FLOW_MARK}}', uri)
            for language in ('ru', 'en'):
                html = asset(name, language)
                assert b'href="' + uri + b'"' in html and b'src="' + uri + b'"' in html
        assert asset(name, 'ru') == raw
        assert not re.search('[А-Яа-яЁё]', asset(name, 'en').decode())
    assert b'buffers the original' in asset('watch.html', 'en')
    with pytest.raises(ValueError):
        asset('../config', 'en')


def test_new_drive_connection_checks_read_before_selecting(monkeypatch, tmp_path):
    # A standalone rclone double exercises subprocess arguments and state across calls.
    fake = tmp_path / 'rclone'
    fake.write_text('#!/usr/bin/env python3\n' + """
import json,sys
from pathlib import Path
args = sys.argv[1:]
assert args.pop() == '--ask-password=false'
saved = Path(__file__).with_name('new-drive')
if args == ['listremotes']:
    print('existing:')
elif args[:2] == ['config', 'create']:
    assert args[2].startswith('flow-') and args[3:6] == ['drive', 'scope=drive', 'config_is_local=true']
    assert args[6].startswith('config_template=<!doctype html>') and '{{ if .OK }}' in args[6]
    assert args[7:] == ['--no-output']
    saved.write_text(args[2])
elif args == ['listremotes', '--json']:
    print(json.dumps([{'name': saved.read_text(), 'type': 'drive'}]))
else:
    assert args[:3] == ['lsf', saved.read_text() + ':', '--dirs-only']
    saved.with_suffix('.read').touch()
""")
    fake.chmod(0o700)
    monkeypatch.setattr(setup_view, 'tool', lambda name: str(fake))
    assert setup_view.connect_drive('').startswith('flow-')
    assert (tmp_path / 'new-drive.read').exists()
