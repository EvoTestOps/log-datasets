"""Download every enabled dataset for real, one at a time: download, check, delete, next.

Not part of the unit tests: it fetches ~9 GB and can take hours. Each dataset goes to a new
temporary folder in the first --location with enough free space, and only that folder is deleted.
The downloader itself retries temporary server problems. Once it gives up on a dataset, no more
requests go to that host in this run, in case it is blocking or limiting us.

    uv run python tests/full_download.py --location ~/ /mnt/c/Users/me/
    uv run python tests/full_download.py --location ~/ --datasets logevol bgl
    uv run python tests/full_download.py --check-existing ~/Datasets   # no download, no delete
"""
import argparse
import csv
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

from log_dataset_downloader import list_datasets

MIB, GIB = 2**20, 2**30
SPARE = 2 * GIB  # leave at least this much free on the disk
SIZE_TOLERANCE = 0.02

# name: (download bytes, files, unpacked bytes, glob of files to count lines in, lines)
# Glob and lines are None where the README has no plain line count. Sizes are sums of file sizes,
# so they can differ slightly from the README, which gives space used on disk.
EXPECTED = {
    'security_datasets': (13 * 1024, 1, 180_023, '*.json', 118),
    'adfa': (2.3 * MIB, 5952, 8_756_422, None, None),
    'iot23': (2.8 * MIB, 1, 2_926_718, '*.labeled', 23_145 + 9),
    'hadoop': (3.3 * MIB, 980, 48_600_001, 'application_*/*.log', 394_308),
    'syslog': (6.0 * MIB, 3, 92_646_744, '*.log', 797_996),
    'loghub_sample_csv': (6.1 * MIB, 16, 6_383_857, '*.csv', 32_000 + 16),
    'awsctd': (9.7 * MIB, 66, 585_657_190, None, None),
    'nginx_json': (11.6 * MIB, 1, 11.6 * MIB, '*', 51_462),
    'iis': (16 * MIB, 3, 16_703_943, '*.log', 55_826 + 12),
    'logfmt': (22 * MIB, 4, 23_071_408, '*.txt', 56_097),  # README: 56,100, as 3 files lack a final newline
    'zeek': (44 * MIB, 35, 225_766_048, '*.log', 1_474_104 + 315),
    'bgl': (55 * MIB, 2, 743_186_277, 'BGL.log', 4_747_963),
    'logevol': (56.2 * MIB, 1, 56.2 * MIB, None, None),  # saved as is, not unpacked
    'openstack-line-labels-22': (78 * MIB, 1, 82_130_578, '*.csv', 217_534 + 1),
    'ait_ads': (92 * MIB, 17, 2_857_702_804, '*.json', 2_655_821),
    'hdfs': (178 * MIB, 7, 1_828_043_147, 'HDFS.log', 11_175_629),
    'access_log': (0, 2, 3_515_894_767, 'access.log', 10_365_152),  # from a local archive
    'nezha': (335 * MIB, 1171, 3_038_161_558, None, None),
    'liberty': (641 * MIB, 1, 31_704_047_561, '*.log', 265_569_231),
    'openstack-seq-labels-19': (780 * MIB, 57_833, 9_400_794_821, None, None),
    'spirit': (864 * MIB, 1, 40_094_275_858, '*.log', 272_298_969),
    'lo2v1': (1020 * MIB, 37_900, 17_618_795_746, None, None),  # 37,800 logs, 100 metrics files
    'thunderbird': (1933 * MIB, 1, 31_862_496_114, '*.log', 211_212_192),
    'lo2v2': (2770 * MIB, 43_084, 16_358_669_081, 'light-oauth2-logs/*/*/*.log', 103_140_992),
}


def count_lines(path):
    """Count newlines, like `wc -l` and the README."""
    with open(path, 'rb') as f:
        return sum(block.count(b'\n') for block in iter(lambda: f.read(8 * MIB), b''))


def check(name, folder):
    """Return a list of problems; an empty list means the dataset looks right."""
    _, files, size, pattern, lines = EXPECTED[name]
    problems = []
    found = [p for p in folder.rglob('*') if p.is_file()]
    if len(found) != files:
        problems.append(f'{len(found):,} files, expected {files:,}')
    found_size = sum(p.stat().st_size for p in found)
    if abs(found_size - size) > SIZE_TOLERANCE * size:
        problems.append(f'{found_size / MIB:,.1f} MiB, expected {size / MIB:,.1f} MiB')
    # A server that answers with an error or challenge page still looks like a finished download.
    for path in folder.iterdir():
        if path.is_file():
            with open(path, 'rb') as f:
                if f.read(200).lstrip().lower().startswith((b'<!doctype html', b'<html')):
                    problems.append(f'{path.name} is a web page')
    if pattern:
        found_lines = sum(count_lines(p) for p in folder.glob(pattern) if p.is_file())
        if found_lines != lines:
            problems.append(f'{found_lines:,} lines, expected {lines:,}')
    return problems


def pick_location(name, locations):
    """First location that fits the archive and the unpacked files, which coexist for a while."""
    need = EXPECTED[name][0] + EXPECTED[name][2] + SPARE
    return next((loc for loc in locations if shutil.disk_usage(loc).free >= need), None)


def hosts_of(dataset):
    if dataset.get('local_archive'):
        return set()
    return {urlsplit(url).hostname for url in dataset.get('urls') or [dataset['url']]}


def run_downloader(name, folder):
    """Run the command users run, showing its output live. Return its exit code and output."""
    command = [sys.executable, '-u', '-m', 'log_dataset_downloader.download_data',
               '--datasets', name, '--location', folder]
    output = b''
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        try:
            while chunk := process.stdout.read1(65536):
                sys.stdout.buffer.write(chunk)
                sys.stdout.buffer.flush()
                output = (output + chunk)[-20_000:]  # progress bars are long, the error is last
        except BaseException:
            process.kill()
            raise
    return process.returncode, output.decode('utf-8', 'replace')


def explain_failure(name, output, hosts):
    """Say in plain words why a download failed, followed by the downloader's own message."""
    error = output.rpartition(f'Failed to download {name}: ')[2]
    error = ' '.join(error.partition('Failed to download 1 dataset(s)')[0].split())[-300:]
    host = ', '.join(sorted(hosts)) or 'the local archive'
    # "403 Client Error" comes from requests, "returned error: 403" from git.
    status = re.search(r'\b(\d{3}) (?:Client|Server) Error|returned error: (\d{3})', error)
    status = int(status[1] or status[2]) if status else None
    if status in (403, 429):
        reason = f'possibly blocked or rate limited by {host}'
    elif status in (404, 410):
        reason = f'file no longer at this address on {host}'
    elif (status and status >= 500) or re.search(
            r'timed out|Max retries|Connection|IncompleteRead|is incomplete|resolve host',
            error, re.IGNORECASE):
        reason = f'{host} not available or the connection failed'
    elif re.search(r'not a zip file|not a gzip|not a 7z|could not be opened', error, re.IGNORECASE):
        reason = f'{host} sent something other than the archive, possibly an error or block page'
    else:
        reason = 'download or unpacking failed'
    return f'{reason} ({error})'


def download_and_check(name, locations, hosts, failed_hosts):
    if avoid := hosts & failed_hosts:
        return 'SKIP', f'an earlier download from {", ".join(sorted(avoid))} failed'
    location = pick_location(name, locations)
    if location is None:
        return 'SKIP', 'not enough free space in any location'
    with tempfile.TemporaryDirectory(prefix='log-dataset-test-', dir=location) as temp:
        print(f'Using {temp}', flush=True)
        returncode, output = run_downloader(name, temp)
        if returncode != 0:
            failed_hosts |= hosts
            return 'FAIL', explain_failure(name, output, hosts)
        problems = check(name, Path(temp) / name)
        if any(problem.endswith('is a web page') for problem in problems):
            failed_hosts |= hosts
    return ('FAIL', '; '.join(problems)) if problems else ('PASS', '')


def check_existing(name, root):
    folder = root / name
    if not folder.is_dir():
        return 'SKIP', f'{folder} not found'
    problems = check(name, folder)
    return ('FAIL', '; '.join(problems)) if problems else ('PASS', '')


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--location', nargs='+', type=Path, metavar='DIR',
                      help='existing folders to work in, in order of preference')
    mode.add_argument('--check-existing', type=Path, metavar='DIR',
                      help='only check datasets already in DIR; downloads and deletes nothing')
    parser.add_argument('--datasets', nargs='+', metavar='NAME', help='only these datasets')
    parser.add_argument('--report', type=Path, metavar='CSV',
                        help='append each result to this file as soon as it is known')
    args = parser.parse_args()

    # Datasets with download: false are never fetched: lo2v2-full alone unpacks to ~640 GB.
    enabled = {d['name']: d for d in list_datasets() if d.get('download', True)}
    if missing := set(enabled) - set(EXPECTED):
        parser.error(f'add expected values to EXPECTED for: {", ".join(sorted(missing))}')
    if unknown := set(args.datasets or []) - set(enabled):
        parser.error(f'unknown or not enabled by default: {", ".join(sorted(unknown))}')
    for folder in args.location or [args.check_existing]:
        if not folder.expanduser().is_dir():
            parser.error(f'{folder} is not a folder')

    # Smallest first, so that most problems show up early.
    names = sorted(args.datasets or enabled, key=lambda n: EXPECTED[n][0] + EXPECTED[n][2])
    results, failed_hosts = [], set()
    try:
        for i, name in enumerate(names, 1):
            print(f'\n=== {i}/{len(names)} {name}', flush=True)
            start = time.monotonic()
            try:
                if args.check_existing:
                    status, detail = check_existing(name, args.check_existing.expanduser())
                else:
                    status, detail = download_and_check(
                        name, [loc.expanduser() for loc in args.location],
                        hosts_of(enabled[name]), failed_hosts)
            except OSError as e:
                status, detail = 'FAIL', str(e)
            seconds = round(time.monotonic() - start)
            results.append((name, status, seconds, detail))
            print(f'=== {status} {name} in {seconds} s {detail}', flush=True)
            if args.report:
                with open(args.report, 'a', newline='') as f:
                    csv.writer(f).writerow([time.strftime('%Y-%m-%d %H:%M:%S'), *results[-1]])
    except KeyboardInterrupt:
        print('\nInterrupted.')

    print('\nSummary')
    for name, status, seconds, detail in results:
        print(f'  {status}  {name:<26}{seconds:>6} s  {detail}'.rstrip())
    passed = sum(r[1] == 'PASS' for r in results)
    print(f'{passed} of {len(names)} passed')
    return 0 if passed == len(names) else 1


if __name__ == '__main__':
    sys.exit(main())
