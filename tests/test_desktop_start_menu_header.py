"""The head of the Desktop page's start menu: the signed-in person's own name, "You" when there is none."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = (Path(__file__).resolve().parent.parent / 'default-pages' / 'desktop.html').read_text(encoding='utf-8')


def test_the_start_menu_head_holds_no_fixed_name():
    assert re.findall(r'<div class="sm-user">(.*?)</div>', PAGE) == ['${_escHtml(startMenuName())}']


def test_the_name_is_the_accounts_own_else_you():
    node = shutil.which('node')
    if not node:
        pytest.skip('node not on PATH')
    found = re.search(r'^function startMenuName\(\) \{.*?^\}', PAGE, re.M | re.S)
    assert found, 'the page has no startMenuName()'
    script = found.group(0) + """
const of = (parent) => { globalThis.window = { parent }; return startMenuName(); };
const locked = { get AuthModule() { throw new Error('another origin'); } };
console.log(JSON.stringify([
  of({ AuthModule: { user: { firstName: 'Sample', username: 'sample7' } } }),
  of({ AuthModule: { user: { firstName: null, username: 'sample7' } } }),
  of({ AuthModule: { user: { firstName: '', username: null } } }),
  of({ AuthModule: { user: null } }), of({}), of(locked)]));
"""
    done = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == ['Sample', 'sample7', 'You', 'You', 'You', 'You']
