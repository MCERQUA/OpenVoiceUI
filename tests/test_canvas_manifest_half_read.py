"""The page list is written in place, so a reader can meet half of it. Half a list is never taken for an empty one."""
import json
import threading
import time

import pytest


@pytest.fixture()
def canvas(tmp_path, monkeypatch):
    import routes.canvas as canvas
    monkeypatch.setattr(canvas, 'CANVAS_PAGES_DIR', tmp_path / 'pages')
    monkeypatch.setattr(canvas, 'CANVAS_MANIFEST_PATH', tmp_path / 'm.json')
    monkeypatch.setattr(canvas, '_manifest_cache', {'data': None, 'mtime': 0})
    monkeypatch.setattr(canvas, '_MANIFEST_READ_WAIT_S', 0.02)
    (tmp_path / 'pages').mkdir()
    return canvas


FULL = json.dumps({'version': 1, 'categories': {}, 'pages': {f'p{i}': {'filename': f'p{i}.html', 'is_public': True} for i in range(300)}})


def test_a_list_that_is_being_written_by_another_program_is_read_again(canvas):
    canvas.CANVAS_MANIFEST_PATH.write_text(FULL[:5000])
    t = threading.Timer(0.03, lambda: canvas.CANVAS_MANIFEST_PATH.write_text(FULL))
    t.start()
    assert len(canvas.load_canvas_manifest()['pages']) == 300
    t.join()


def test_a_list_that_stays_broken_is_served_from_the_last_good_one(canvas):
    canvas.CANVAS_MANIFEST_PATH.write_text(FULL)
    assert len(canvas.load_canvas_manifest()['pages']) == 300
    time.sleep(0.02)
    canvas.CANVAS_MANIFEST_PATH.write_text(FULL[:5000])
    canvas._manifest_cache['mtime'] = 1
    assert len(canvas.load_canvas_manifest()['pages']) == 300


def test_without_a_good_one_nothing_is_written_over_the_broken_file(canvas):
    canvas.CANVAS_MANIFEST_PATH.write_text(FULL[:5000])
    m = canvas.load_canvas_manifest()
    assert m['pages'] == {}
    assert canvas.save_canvas_manifest(m) is False
    canvas.sync_canvas_manifest()
    assert canvas.CANVAS_MANIFEST_PATH.read_text() == FULL[:5000]


@pytest.mark.parametrize('content', [None, ''])
def test_a_new_account_starts_with_an_empty_list_that_can_be_saved(canvas, content):
    if content is not None:
        canvas.CANVAS_MANIFEST_PATH.write_text(content)
    m = canvas.load_canvas_manifest()
    m['pages']['a'] = {'filename': 'a.html'}
    assert canvas.save_canvas_manifest(m) is True
    assert list(json.loads(canvas.CANVAS_MANIFEST_PATH.read_text())['pages']) == ['a']


def test_many_readers_and_a_writer_never_meet_half_a_list(canvas, caplog):
    canvas.CANVAS_MANIFEST_PATH.write_text(FULL)
    seen, stop = [], time.time() + 1.5

    def read():
        while time.time() < stop:
            canvas._manifest_cache['mtime'] = 0
            seen.append(len(canvas.load_canvas_manifest()['pages']))

    readers = [threading.Thread(target=read) for _ in range(4)]
    [t.start() for t in readers]
    while time.time() < stop:
        assert canvas.save_canvas_manifest(json.loads(FULL))
    [t.join() for t in readers]
    assert set(seen) == {300} and 'Failed to load' not in caplog.text


def test_the_desktop_page_never_saves_over_a_layout_it_could_not_read():
    import shutil, subprocess
    from pathlib import Path
    if not shutil.which('node'):
        pytest.skip('node is not installed')
    f = Path(__file__).parent / 'js' / 'desktop-layout-not-read.test.js'
    r = subprocess.run(['node', str(f)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
