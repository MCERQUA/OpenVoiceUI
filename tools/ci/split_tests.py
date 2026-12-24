#!/usr/bin/env python3
"""Split the test suite into parts that CI runs at the same time.

    split_tests.py list PART PARTS   the test files of one part, in the order pytest runs them
    split_tests.py plan PARTS        files and expected seconds of every part
    split_tests.py renew SOURCE...   new times from a run: a GitHub run number or saved log files

Loaded as a pytest plugin (`-p tools.ci.split_tests`) it also reports the seconds per test file,
which is what `renew` reads.

A file listed in test_times.json is placed by its time, longest first, into the lightest part.
A file that is not listed yet counts as average and is added afterwards: it moves none of the
listed files, but it can move other files that are not listed yet.
"""
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TIMES = Path(__file__).resolve().with_name('test_times.json')
TIME_LINE = re.compile(r'file-seconds (\d+\.\d+) (tests/\S+\.py)\s*$')


def test_files(root=ROOT):
    """Every test file, in pytest's own order (by name, folder by folder)."""
    found = [p.relative_to(root) for p in (root / 'tests').rglob('test_*.py')]
    return [p.as_posix() for p in sorted(found, key=lambda p: p.parts)]


def load_times(path=TIMES):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def split(files, times, parts):
    """Return (files of each part, expected seconds of each part)."""
    average = sum(times.values()) / len(times) if times else 1.0
    listed = sorted((f for f in files if f in times), key=lambda f: (-times[f], f))
    unlisted = [f for f in files if f not in times]
    loads = [0.0] * parts
    part_of = {}
    for name in listed + unlisted:
        lightest = loads.index(min(loads))
        part_of[name] = lightest
        loads[lightest] += times.get(name, average)
    return [[f for f in files if part_of[f] == n] for n in range(parts)], loads


def renew(sources):
    seen = defaultdict(list)
    for source in sources:
        if source.isdigit():
            log = subprocess.run(['gh', 'run', 'view', source, '--log'], cwd=ROOT, check=True,
                                 capture_output=True, text=True, errors='replace').stdout
        else:
            log = Path(source).read_text(encoding='utf-8', errors='replace')
        for line in log.splitlines():
            match = TIME_LINE.search(line)
            if match:
                seen[match.group(2)].append(float(match.group(1)))
    if not seen:
        sys.exit('no "file-seconds" lines found: the old times are kept')
    old = load_times()
    times = {}
    for name in test_files():
        if name in seen:
            times[name] = round(sum(seen[name]) / len(seen[name]), 2)
        elif name in old:
            times[name] = old[name]
    TIMES.write_text(json.dumps(times, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    print(f'{len(seen)} files timed, {len(times)} written to {TIMES.relative_to(ROOT)}')


def main(argv):
    if len(argv) == 3 and argv[0] == 'list':
        part, parts = int(argv[1]), int(argv[2])
        if not 1 <= part <= parts:
            sys.exit(f'part {part} of {parts} does not exist')
        chosen = split(test_files(), load_times(), parts)[0][part - 1]
        if not chosen:
            sys.exit(f'part {part} of {parts} has no test files')
        print('\n'.join(chosen))
    elif len(argv) == 2 and argv[0] == 'plan':
        chosen, loads = split(test_files(), load_times(), int(argv[1]))
        for number, (names, seconds) in enumerate(zip(chosen, loads), 1):
            print(f'part {number}: {len(names)} files, {seconds:.0f}s')
    elif len(argv) >= 2 and argv[0] == 'renew':
        renew(argv[1:])
    else:
        sys.exit(__doc__)


# pytest plugin hooks: only active with `-p tools.ci.split_tests`.
_seconds = defaultdict(float)


def pytest_runtest_logreport(report):
    _seconds[report.nodeid.split('::')[0]] += report.duration


def pytest_terminal_summary(terminalreporter):
    slowest = sorted(_seconds.items(), key=lambda item: -item[1])
    terminalreporter.section('ten slowest test files')
    for name, seconds in slowest[:10]:
        terminalreporter.write_line(f'{seconds:8.1f}s  {name}')
    terminalreporter.section('seconds per test file')
    for name, seconds in sorted(_seconds.items()):
        terminalreporter.write_line(f'file-seconds {seconds:.2f} {name}')


if __name__ == '__main__':
    main(sys.argv[1:])
