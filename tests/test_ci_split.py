"""CI runs the suite in parts: together the parts are every test file, and `test` is green only
when every part succeeded."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from tools.ci import split_tests

ROOT = Path(__file__).resolve().parents[1]
JOBS = yaml.safe_load((ROOT / '.github/workflows/tests.yml').read_text(encoding='utf-8'))['jobs']
PARTS = len(JOBS['part']['strategy']['matrix']['part'])


def _on_disk(root):
    """Found independently of the splitter."""
    return sorted(Path(folder, name).relative_to(root).as_posix()
                  for folder, _, names in os.walk(root / 'tests')
                  for name in names if name.startswith('test_') and name.endswith('.py'))


def _assert_whole(chosen, root):
    together = [name for part in chosen for name in part]
    assert sorted(together) == _on_disk(root)  # none missing, none twice
    assert all(chosen), 'a part without test files'
    for part in chosen:
        assert part == sorted(part, key=lambda name: Path(name).parts)  # pytest's own order


def test_the_parts_are_every_test_file_exactly_once():
    chosen, _ = split_tests.split(split_tests.test_files(), split_tests.load_times(), PARTS)
    _assert_whole(chosen, ROOT)
    # neither the splitter nor _on_disk looks into a linked folder, so its tests would be in no part
    assert not [name for folder, names, _ in os.walk(ROOT / 'tests') for name in names if Path(folder, name).is_symlink()]


def test_the_splitter_looks_for_the_names_pytest_collects(pytestconfig):
    # wider names in pytest.ini would collect files that no part runs: change split_tests.test_files with them
    assert pytestconfig.getini('python_files') == ['test_*.py']
    assert pytestconfig.getini('testpaths') == ['tests']


def test_a_new_file_lands_in_one_part_and_moves_no_other(tmp_path):
    names = [f'tests/test_{letter}.py' for letter in 'abcdefg']
    (tmp_path / 'tests' / 'deeper').mkdir(parents=True)
    for name in names:
        (tmp_path / name).write_text('', encoding='utf-8')
    times = {name: float(n) for n, name in enumerate(names, 1)}
    before, _ = split_tests.split(split_tests.test_files(tmp_path), times, 3)
    for name in ('tests/test_bb_new.py', 'tests/deeper/test_new.py'):
        (tmp_path / name).write_text('', encoding='utf-8')
    after, _ = split_tests.split(split_tests.test_files(tmp_path), times, 3)
    _assert_whole(after, tmp_path)
    for old, new in zip(before, after):
        assert set(old) <= set(new)


def test_the_workflow_runs_every_part():
    matrix = JOBS['part']['strategy']['matrix']
    assert matrix == {'part': list(range(1, PARTS + 1))}
    run = JOBS['part']['steps'][-1]['run']
    assert 'list ${{ matrix.part }} ${{ strategy.job-total }}' in run
    assert 'continue-on-error' not in str(JOBS)


def test_the_required_check_waits_for_the_parts_and_always_runs():
    gate = JOBS['test']
    assert gate['name'] == 'test'
    assert gate['needs'] == ['part']
    assert gate['if'] == 'always()'
    assert gate['steps'][0]['env'] == {'PARTS_RESULT': '${{ needs.part.result }}'}


@pytest.mark.skipif(not shutil.which('bash'), reason='needs bash')
@pytest.mark.parametrize('result, green', [
    ('success', True), ('failure', False), ('cancelled', False), ('skipped', False), ('', False),
])
def test_the_required_check_is_green_only_after_success(result, green):
    script = JOBS['test']['steps'][0]['run']
    done = subprocess.run(['bash', '-e', '-c', script], env={**os.environ, 'PARTS_RESULT': result},
                          capture_output=True, timeout=30)
    assert (done.returncode == 0) is green
