"""The head of the Desktop page's start menu: a neutral word, so no installation shows somebody's name."""
import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / 'default-pages' / 'desktop.html'


def test_the_start_menu_head_names_no_person():
    heads = re.findall(r'<div class="sm-user">(.*?)</div>', PAGE.read_text(encoding='utf-8'))
    assert heads == ['Welcome']
