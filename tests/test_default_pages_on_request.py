"""Pages for play are placed only where they were asked for."""
from pathlib import Path

import pytest

from services.default_pages import ON_REQUEST, seed_default_pages

SOURCE = Path(__file__).resolve().parent.parent / 'default-pages'


def seed(tmp_path):
    seed_default_pages(SOURCE, tmp_path / 'pages', tmp_path / 'kept.json')
    return {p.name for p in (tmp_path / 'pages').iterdir()}


def test_every_page_on_request_exists():
    assert ON_REQUEST and all((SOURCE / n).is_file() for n in ON_REQUEST)


def test_a_new_installation_gets_none_of_them(tmp_path, monkeypatch):
    monkeypatch.delenv('EXTRA_PAGES', raising=False)
    placed = seed(tmp_path)
    assert not placed & ON_REQUEST
    assert {'desktop.html', 'sing-along.html'} <= placed


@pytest.mark.parametrize('setting', ['dj-booth', ' dj-booth.html , nothing-like-it'])
def test_only_the_one_that_was_asked_for(tmp_path, monkeypatch, setting):
    monkeypatch.setenv('EXTRA_PAGES', setting)
    assert seed(tmp_path) & ON_REQUEST == {'dj-booth.html'}


def test_an_installed_one_stays(tmp_path, monkeypatch):
    monkeypatch.setenv('EXTRA_PAGES', 'beat-game')
    seed(tmp_path)
    monkeypatch.delenv('EXTRA_PAGES')
    assert seed(tmp_path) & ON_REQUEST == {'beat-game.html'}
