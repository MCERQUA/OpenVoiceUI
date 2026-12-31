"""New pages in a filed category are known, not loose on the desktop.

The changed part of fetchManifest is cut out of desktop.html by its text
(from ``const newFound`` to the ``saveState();`` that follows it) and run
with node against made-up PAGES / desktopPages / knownPages.  The cut-out
works on the old file too, so running this suite against the old
desktop.html is red: a new quote used to go onto the desktop.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

DESKTOP_HTML = Path(__file__).resolve().parents[1] / "default-pages" / "desktop.html"

# The newFound block exactly as it was before the fix.
_OLD_BLOCK = """const newFound = currentIds.filter(id => !knownPages.includes(id));
      if (newFound.length > 0) {
        newFound.forEach(id => {
          desktopPages.push(id);
          knownPages.push(id);
        });
        saveState();"""


def _extract_new_found(html_text):
    """Cut the changed newFound block out of desktop.html by its text.

    Returns the text from ``const newFound`` through its ``saveState();``,
    plus the ``}`` that closes ``if (newFound.length > 0) {``.
    """
    start = html_text.index("const newFound")
    end = html_text.index("saveState();", start) + len("saveState();")
    return html_text[start:end] + "\n}\n"


def _old_html(html_text):
    """The same desktop.html with the newFound block swapped for the old one."""
    start = html_text.index("const newFound")
    end = html_text.index("saveState();", start) + len("saveState();")
    return html_text[:start] + _OLD_BLOCK + html_text[end:]


def _run_new_found(tmp_path, pages, desktop_pages, known_pages, current_ids,
                   html_text=None):
    if html_text is None:
        html_text = DESKTOP_HTML.read_text(encoding="utf-8")
    if not shutil.which("node"):
        pytest.fail("node not found on PATH")
    script = tmp_path / "new_found.js"
    script.write_text(
        "let PAGES = %s;\n"
        "let desktopPages = %s;\n"
        "let knownPages = %s;\n"
        "const currentIds = %s;\n"
        "function saveState() {}\n"
        "%s"
        "console.log(JSON.stringify({desktopPages: desktopPages, knownPages: knownPages}));\n"
        % (json.dumps(pages), json.dumps(desktop_pages),
           json.dumps(known_pages), json.dumps(current_ids),
           _extract_new_found(html_text)),
        encoding="utf-8",
    )
    result = subprocess.run(["node", str(script)], capture_output=True,
                            text=True)
    if result.returncode != 0:
        pytest.fail("node failed:\n%s\n%s" % (result.stdout, result.stderr))
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_new_quotes_page_is_known_but_not_on_desktop(tmp_path):
    pages = {
        "existing-page": {"cat": "reference"},
        "quote-42": {"cat": "quotes"},
    }
    out = _run_new_found(
        tmp_path, pages, [], ["existing-page"],
        ["existing-page", "quote-42"])
    assert "quote-42" in out["knownPages"]
    assert "quote-42" not in out["desktopPages"]
    assert out["desktopPages"] == []


def test_quotes_board_goes_on_desktop(tmp_path):
    pages = {
        "existing-page": {"cat": "reference"},
        "quotes": {"cat": "quotes"},
    }
    out = _run_new_found(
        tmp_path, pages, [], ["existing-page"],
        ["existing-page", "quotes"])
    assert "quotes" in out["knownPages"]
    assert out["desktopPages"] == ["quotes"]


def test_new_page_of_other_category_goes_on_desktop(tmp_path):
    pages = {
        "existing-page": {"cat": "reference"},
        "new-tool": {"cat": "business-tools"},
    }
    out = _run_new_found(
        tmp_path, pages, [], ["existing-page"],
        ["existing-page", "new-tool"])
    assert "new-tool" in out["knownPages"]
    assert out["desktopPages"] == ["new-tool"]


def test_already_placed_quotes_page_stays(tmp_path):
    pages = {
        "existing-page": {"cat": "reference"},
        "placed-quote": {"cat": "quotes"},
    }
    out = _run_new_found(
        tmp_path, pages, ["placed-quote"], ["existing-page"],
        ["existing-page", "placed-quote"])
    assert "placed-quote" in out["knownPages"]
    # Already on the desktop by hand: stays, exactly once, not re-added.
    assert out["desktopPages"] == ["placed-quote"]


def test_old_logic_puts_quotes_on_desktop_new_logic_files_them(tmp_path):
    pages = {
        "existing-page": {"cat": "reference"},
        "quote-42": {"cat": "quotes"},
    }
    html_text = DESKTOP_HTML.read_text(encoding="utf-8")
    old = _run_new_found(tmp_path, pages, [], ["existing-page"],
                         ["existing-page", "quote-42"],
                         html_text=_old_html(html_text))
    assert "quote-42" in old["desktopPages"]
    new = _run_new_found(tmp_path, pages, [], ["existing-page"],
                         ["existing-page", "quote-42"], html_text=html_text)
    assert "quote-42" not in new["desktopPages"]
    # On the old file the extracted block is the old block, so the new
    # logic check above is red there: quote-42 lands on the desktop.


def test_filed_categories_is_quotes_only():
    html_text = DESKTOP_HTML.read_text(encoding="utf-8")
    assert "const FILED_CATEGORIES = new Set(['quotes']);" in html_text
