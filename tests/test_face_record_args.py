"""The video is cut by calling the program with a list of arguments, so a name with a space, a quote or a
semicolon stays one name."""
import os
import subprocess
import sys
import types

VIDEO = '/tmp/first take "one".webm'
TAG = 'two words; "quoted"'


class _Video:
    async def path(self):
        return VIDEO


class _Page:
    video = _Video()

    async def wait_for_timeout(self, ms):
        pass

    async def evaluate(self, script, arg=None):
        return {'capture': 'sim', 'captureRate': 1, 'style': 'chill'}


class _Closes:
    async def close(self):
        pass


class _Static:
    url = 'http://127.0.0.1:9/'

    def __init__(self, root):
        pass

    def stop(self):
        pass


class _Playwright:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


async def _open_app(*args, **kwargs):
    return _Closes(), _Closes(), _Page(), []


fake = types.ModuleType('ovu_page')
fake.Static, fake.open_app, fake.async_playwright = _Static, _open_app, _Playwright
sys.modules['ovu_page'] = fake
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools', 'face-mascot', 'browser'))
import ovu_record  # noqa: E402


def _drive(coroutine):
    """Every await here is on a stand-in that returns at once, so no event loop (and no socket) is needed."""
    try:
        coroutine.send(None)
    except StopIteration as done:
        return done.value
    raise AssertionError('the call waited on something real')


def test_names_stay_single_arguments(monkeypatch, tmp_path):
    shell, calls = [], []
    monkeypatch.setattr(os, 'system', lambda command: shell.append(command) or 0)

    def _run(args, *a, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(subprocess, 'run', _run)
    result = _drive(ovu_record.one(str(tmp_path), str(tmp_path), TAG, 'chill', 'desktop'))
    out = os.path.join(str(tmp_path), '%s_chill_desktop.mp4' % TAG)
    assert shell == []
    assert len(calls) == 1
    args, kw = calls[0]
    assert isinstance(args, list)
    assert not kw.get('shell')
    assert args[0] == 'ffmpeg'
    assert args.count(VIDEO) == 1 and args[args.index(VIDEO) - 1] == '-i'
    assert args[-1] == out
    for flag, value in (('-loglevel', 'error'), ('-t', '6'), ('-c:v', 'libx264'), ('-crf', '18'),
                        ('-pix_fmt', 'yuv420p'), ('-r', '30')):
        assert args[args.index(flag) + 1] == value
    assert '-y' in args
    assert args.index('-ss') < args.index('-i')
    assert result['out'] == out
