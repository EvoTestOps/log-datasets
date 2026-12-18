import json
import math
import os
import requests
import argparse
import yaml
import shutil
import tarfile
import time
from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from zipfile import ZipFile
import gzip
from tqdm import tqdm

DEFAULT_CONFIG = Path(__file__).with_name('datasets.yml')

try:
    VERSION = version('log-datasets')
except PackageNotFoundError:  # run from a source folder that is not installed
    VERSION = 'unknown'
# Zenodo asks automated clients to identify themselves and may block the 'python-requests' default.
USER_AGENT = f'log-datasets/{VERSION}'
TIMEOUT = 120  # seconds for each wait for data, not for the whole transfer
# Only temporary server problems are tried again. 403 and 429 may mean that the
# server wants us to stop, so they fail at once.
RETRY_STATUSES = (500, 502, 503, 504)  # Zenodo sends 500 now and then too
RETRY_WAITS = (60, 120, 300)  # seconds before the 2nd, 3rd and 4th attempt


class DownloadError(Exception):
    """One or more datasets could not be downloaded."""


def load_datasets(yaml_file):
    """
    Load datasets from a YAML file.
    
    Args:
        yaml_file (str): Path to the YAML file.
    
    Returns:
        dict: A dictionary containing the root folder and a list of datasets.
    """
    with open(yaml_file, 'r') as file:
        data = yaml.safe_load(file)
    return data

def is_temporary(error):
    """Whether a failed request is worth repeating: an overloaded server or a timeout."""
    if isinstance(error, requests.HTTPError):
        return error.response.status_code in RETRY_STATUSES
    # A timeout in the middle of a transfer arrives as a ConnectionError.
    return isinstance(error, requests.Timeout) or (
        isinstance(error, requests.ConnectionError) and 'timed out' in str(error).lower())

def download_file(url, dest_folder):
    """
    Downloads a file from the given URL to the specified destination folder. Temporary server
    problems are retried after a wait, each time from the beginning of the file.
    
    Args:
        url (str): The URL of the file to download.
        dest_folder (str): The directory where the file should be saved.
    """
    os.makedirs(dest_folder, exist_ok=True)
    filename = source_name(url)
    file_path = os.path.join(dest_folder, filename)
    
    # Check if file already exists
    if os.path.exists(file_path):
        return file_path
    
    for wait in (*RETRY_WAITS, None):
        try:
            fetch_file(url, file_path)
            return file_path
        except requests.RequestException as e:
            if wait is None or not is_temporary(e):
                raise
            print(f'Temporary problem with {filename}: {e}. Trying again in {wait} seconds.',
                  flush=True)
            time.sleep(wait)

def fetch_file(url, file_path):
    """Make one attempt to download a URL to file_path, overwriting what is there."""
    filename = os.path.basename(file_path)
    with requests.get(url, stream=True, timeout=TIMEOUT, headers={'User-Agent': USER_AGENT}) as r:
        r.raise_for_status()
        is_compressed_transfer = 'content-encoding' in r.headers
        total_size = 0 if is_compressed_transfer else int(r.headers.get('content-length', 0))
        with tqdm(total=total_size or None, unit='iB', unit_scale=True, desc=filename) as t:
            with open(file_path, 'wb') as f:
                for chunk in r.iter_content(chunk_size=1024):
                    t.update(len(chunk))
                    f.write(chunk)
    downloaded_size = os.path.getsize(file_path)
    if total_size != 0 and downloaded_size != total_size:
        raise DownloadError(f'{filename} is incomplete: got {downloaded_size} of {total_size} bytes')

def unzip_file(zip_path, dest_folder):
    """
    Unzips a ZIP file to the specified destination folder.
    
    Args:
        zip_path (str): The path to the ZIP file.
        dest_folder (str): The directory where the contents should be extracted.
    """
    with ZipFile(zip_path, 'r') as zip_ref:
        zip_ref.extractall(dest_folder)
    print(f'Extracted {zip_path} to {dest_folder}')

def is_tar(path):
    """Whether a path is a tar archive, gzipped or not.

    Checked before the plain-gzip branch everywhere, because '.tar.gz' also ends with '.gz' and
    gunzipping it just leaves a tar file lying there under a .log name.
    """
    return path.endswith(('.tar', '.tar.gz', '.tgz', '.tar.bz2', '.tar.xz'))

def untar_file(tar_path, dest_folder):
    """
    Extracts a tar archive (optionally compressed) to the specified destination folder.

    Args:
        tar_path (str): The path to the tar archive.
        dest_folder (str): The directory where the contents should be extracted.
    """
    os.makedirs(dest_folder, exist_ok=True)
    with tarfile.open(tar_path, 'r:*') as tar:
        try:
            tar.extractall(dest_folder, filter='data')
        except TypeError:
            # Early Python 3.10 and 3.11 patch releases lack the extraction filter.
            tar.extractall(dest_folder)
    print(f'Extracted {tar_path} to {dest_folder}')

def ungzip_file(gz_path, dest_folder):
    """
    Unzips a GZ file to the specified destination folder and moves the extracted contents
    to the destination folder.
    
    Args:
        gz_path (str): The path to the GZ file.
        dest_folder (str): The directory where the contents should be extracted and moved.
    """
    # Ensure the destination folder exists
    os.makedirs(dest_folder, exist_ok=True)
    # Create the path for the extracted file. The '.log' is only appended when the name inside the
    # archive has none of its own: the supercomputer logs arrive as 'liberty2.gz' and want to land
    # as 'liberty2.log', but Zeek names its files already and 'conn.log.gz' would otherwise be
    # extracted to 'conn.log.log'.
    filename = os.path.basename(gz_path)
    if filename.endswith('.gz'):
        filename = filename[:-len('.gz')]
    if not os.path.splitext(filename)[1]:
        filename += '.log'
    file_path = os.path.join(dest_folder, filename)
    # Extract the GZ file
    with gzip.open(gz_path, 'rb') as f_in:
        with open(file_path, 'wb') as f_out:
            shutil.copyfileobj(f_in, f_out)
    print(f'Extracted {gz_path} to {file_path}')
    
    # If the extracted file is a directory, move its contents to the destination folder
    if os.path.isdir(file_path):
        for item in os.listdir(file_path):
            item_path = os.path.join(file_path, item)
            shutil.move(item_path, dest_folder)
        # Remove the now-empty directory
        os.rmdir(file_path)
        print(f'Moved contents of {file_path} to {dest_folder}')
    else:
        print(f'{file_path} is not a directory, no additional moving needed.')

def un7z_file(sevenz_path, dest_folder):
    import py7zr
    """
    Extracts a 7z file to the specified destination folder.
    
    Args:
        sevenz_path (str): The path to the 7z file.
        dest_folder (str): The directory where the contents should be extracted.
    """
    with py7zr.SevenZipFile(sevenz_path, mode='r') as z:
        z.extractall(path=dest_folder)
    print(f'Extracted {sevenz_path} to {dest_folder}')

def clone_github_repo(repo_url, dest_folder):
    """
    Clones a GitHub repository to the specified destination folder.
    
    Args:
        repo_url (str): The URL of the GitHub repository.
        dest_folder (str): The directory where the repository should be cloned.
    """
    # Importing GitPython fails when the git program is missing, and only GitHub folders need it.
    from git import Repo, RemoteProgress

    class CloneProgress(RemoteProgress):
        def __init__(self):
            super().__init__()
            self.pbar = tqdm(unit='objects', leave=True)

        def update(self, op_code, cur_count, max_count=None, message=''):
            if max_count:
                self.pbar.total = max_count
            self.pbar.n = cur_count
            self.pbar.set_description(f'{message}')
            self.pbar.refresh()

        def __del__(self):
            self.pbar.close()

    os.makedirs(dest_folder, exist_ok=True)
    print(f'Cloning repository {repo_url} into {dest_folder}')
    progress = CloneProgress()
    Repo.clone_from(repo_url, dest_folder, progress=progress)

def move_github_folder(repo_folder, source_path, dest_folder):
    """
    Moves a folder from the cloned GitHub repository to the specified destination folder.
    
    Args:
        repo_folder (str): The path to the cloned GitHub repository.
        source_path (str): The path within the repository to the folder to move.
        dest_folder (str): The directory where the folder should be moved.
    """
    source_folder = os.path.join(repo_folder, source_path)
    if os.path.exists(source_folder):
        print(f'Moving folder {source_folder} to {dest_folder}')
        shutil.move(source_folder, dest_folder)
    else:
        raise DownloadError(f'Folder {source_path} does not exist in the repository.')

def transform_github_url(url):
    """
    Transforms a GitHub URL to the corresponding repository URL and folder path.
    
    Args:
        url (str): The GitHub URL to transform.
    
    Returns:
        tuple: A tuple containing the repository URL and the folder path.
    """
    repo_path = url.split('github.com/')[-1].replace('tree/main/', '')
    repo_url = 'https://github.com/' + '/'.join(repo_path.split('/')[:2]) + '.git'
    folder_path = '/'.join(repo_path.split('/')[2:])
    return repo_url, folder_path

def source_name(url):
    """Use the last path component for both files and GitHub folders."""
    return Path(url.split('?')[0]).name


def _github_folder(url):
    extensions = ('.zip', '.gz', '.7z', '.tar', '.rar', '.csv', '.txt')
    return url and 'github.com' in url and not url.lower().endswith(extensions)


def download_all_parts(name, urls, dest_folder):
    """
    Downloads all parts of a dataset from multiple URLs.
    
    Args:
        name (str): The name of the dataset.
        urls (list): A list of URLs to download parts from.
        dest_folder (str): The destination folder for the dataset.
    """
    cloned_repos = {}
    for url in urls:
        if url is None:
            raise DownloadError(f'No valid URL provided for {name}.')

        filename = source_name(url)
        if _github_folder(url):
            repo_url, folder_path = transform_github_url(url)
            full_dest_folder = os.path.join(dest_folder, filename)
            temp_repo_folder = os.path.join(dest_folder, 'temp_repo')
            
            # Clone the repository if not already cloned
            if repo_url not in cloned_repos:
                cloned_repos[repo_url] = temp_repo_folder
                clone_github_repo(repo_url, temp_repo_folder)
            
            # Move the specific folder to the destination
            move_github_folder(temp_repo_folder, folder_path, full_dest_folder)
        else:
            print(f'Downloading {url} into {dest_folder}')
            download_file(url, dest_folder)

    # Clean up cloned repositories
    for repo_url, repo_folder in cloned_repos.items():
        shutil.rmtree(repo_folder)

def unpack_or_copy(path, dest_folder):
    """Prepare a retained source without modifying it."""
    if os.path.isdir(path):
        shutil.copytree(path, Path(dest_folder) / Path(path).name)
        return
    if path.endswith('.zip'):
        unzip_file(path, dest_folder)
    elif is_tar(path):
        untar_file(path, dest_folder)
    elif path.endswith('.gz'):
        ungzip_file(path, dest_folder)
    elif path.endswith('.7z'):
        un7z_file(path, dest_folder)
    else:
        shutil.copy2(path, dest_folder)


def copy_local_dataset(name, source_folder, dest_folder):
    """
    Copies an already-downloaded dataset folder instead of fetching it again.

    Set local_copy_folder in a custom config to the root_folder of an existing
    collection. The packaged config downloads to ~/Datasets by default.

    Args:
        name (str): The name of the dataset.
        source_folder (str): Path to the already-downloaded dataset folder.
        dest_folder (str): The directory to copy it to.
    """
    print(f'Copying {source_folder} to {dest_folder} (local_copy_folder set).')
    shutil.copytree(source_folder, dest_folder, dirs_exist_ok=True)


LABELS_CHOICES = ['true', 'false', 'partial']
LABELING_LEVEL_CHOICES = ['line', 'sequence', 'time-window']
TYPE_CHOICES = ['raw', 'parsed-all', 'parsed-template-id-only', 'parsed-template-only']


def label_info(dataset):
    # YAML reads `labels: true` as a bool, so normalise to the CLI's strings. An entry without the
    # field (as in configs of your own) is 'unknown' and never matches a --labels filter.
    labels = dataset.get('labels')
    labels = 'unknown' if labels is None else str(labels).lower()
    return labels, dataset.get('labeling_level')


def _size_ranges(min_download_mib=None, max_download_mib=None,
                 min_unpacked_mib=None, max_unpacked_mib=None):
    ranges = []
    for field, low, high in [('download_mib', min_download_mib, max_download_mib),
                             ('unpacked_mib', min_unpacked_mib, max_unpacked_mib)]:
        if low is None and high is None:
            continue
        for limit in (low, high):
            if limit is not None and (not math.isfinite(limit) or limit < 0):
                raise ValueError(f'{field} limits must be finite and non-negative')
        if low is not None and high is not None and low > high:
            raise ValueError(f'{field} minimum cannot exceed maximum')
        ranges.append((field, low, high))
    return ranges


def matches_filters(dataset, labels=None, labeling_levels=None, types=None, size_ranges=()):
    dataset_labels, dataset_level = label_info(dataset)
    if labels is not None and dataset_labels not in labels:
        return False
    if labeling_levels is not None and dataset_level not in labeling_levels:
        return False
    if types is not None and dataset.get('type') not in types:
        return False
    for field, low, high in size_ranges:
        size = dataset.get(field)
        if size is None or (low is not None and size < low) or (high is not None and size > high):
            return False
    return True


@contextmanager
def _staging_folder(folder):
    """Discard interrupted work and clean up on failure."""
    partial = folder.with_name(f'.{folder.name}.partial')
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir(parents=True)
    try:
        yield partial
    finally:
        shutil.rmtree(partial, ignore_errors=True)


def _occupied(folder):
    """Even a hidden file or an empty subdirectory counts as existing data."""
    return folder.is_dir() and any(folder.iterdir())


def _check_sources(name, cache, parts):
    """Require the exact configured set before working with an existing collection."""
    expected = {filename for filename, _ in parts}
    found = {path.name for path in cache.iterdir()}
    problems = []
    for label, files in [('missing', expected - found), ('unexpected', found - expected)]:
        if files:
            problems.append(f'{label} {", ".join(sorted(files))}')
    for filename, url in parts:
        path = cache / filename
        if filename in found and not (path.is_dir() if _github_folder(url) else path.is_file()):
            problems.append(f'wrong file type for {filename}')
    if problems:
        print(f'Skipping {name}: {cache} contains a different set of sources '
              f'({"; ".join(problems)}). No download or extraction.')
        return False
    return True


def _retain_sources(dataset, cache, local_cache=None):
    """Reuse a complete collection, or populate an empty one from a single source."""
    name = dataset['name']
    archive = Path(dataset['local_archive']).expanduser() if dataset.get('local_archive') else None
    if archive:
        parts = [(archive.name, None)]
    else:
        urls = dataset.get('urls') or [dataset.get('url')]
        if not all(urls):
            raise DownloadError(f'No valid URL provided for {name}.')
        parts = [(source_name(url), url) for url in urls]

    sources = []
    seen = set()
    for filename, _ in parts:
        path = cache / filename
        if path in seen:
            raise DownloadError(f'Duplicate source filename for {name}: {filename}. '
                                'Each URL must have a distinct filename or folder name.')
        seen.add(path)
        sources.append(path)
    if _occupied(cache):
        if not _check_sources(name, cache, parts):
            return None
        print(f'Using existing sources for {name} in {cache}. Skipping download.')
        return sources

    if local_cache and _occupied(local_cache):
        if not _check_sources(name, local_cache, parts):
            return None
    else:
        local_cache = None

    with _staging_folder(cache) as partial:
        if local_cache:
            shutil.copytree(local_cache, partial, dirs_exist_ok=True)
        elif archive:
            if not archive.is_file():
                where = f" from {dataset['source_url']}" if dataset.get('source_url') else ''
                raise DownloadError(f'Local archive {archive} for {name} not found. '
                                    f'Download it by hand{where} and re-run.')
            shutil.copy2(archive, partial)
        else:
            download_all_parts(name, urls, str(partial))
        if cache.exists():
            cache.rmdir()
        partial.rename(cache)
    return sources


def fetch_dataset(dataset, root_folder, local_copy_folder=None, *, extract=False):
    """Leave existing data untouched and extract only known sources."""
    root = Path(root_folder)
    name = dataset['name']
    folder = root / name
    cache = root / 'archives' / name
    local = Path(local_copy_folder).expanduser() if local_copy_folder else None
    local_cache = local / 'archives' / name if local else None
    if _occupied(folder) and (extract or not _occupied(cache)):
        print(f'Skipping {name}: {folder} is nonempty. No download or extraction.')
        return folder

    # Prefer the requested layout when the local collection has both.
    if (local and not _occupied(cache) and _occupied(local / name)
            and (extract or not _occupied(local_cache))):
        sources = None
    else:
        sources = _retain_sources(dataset, cache, local_cache)
        if sources is None:
            return None
        if not extract:
            return cache

    with _staging_folder(folder) as partial:
        if sources is None:
            copy_local_dataset(name, str(local / name), str(partial))
        else:
            for source in sources:
                unpack_or_copy(str(source), str(partial))
        if folder.exists():
            folder.rmdir()
        partial.rename(folder)
    return folder


def fetch_datasets(datasets, root_folder, local_copy_folder=None, *,
                   extract=False):
    """Try every dataset before reporting failures, so one dead link does not block the rest."""
    paths, failures = {}, []
    for dataset in datasets:
        name = dataset['name']
        try:
            path = fetch_dataset(dataset, root_folder, local_copy_folder, extract=extract)
            if path is not None:
                paths[name] = path
        except Exception as e:
            print(f'Failed to download {name}: {e}')
            failures.append((name, e))
    if failures:
        details = '\n'.join(f'  {name}: {e}' for name, e in failures)
        raise DownloadError(f'Failed to download {len(failures)} dataset(s):\n{details}') \
            from failures[0][1]
    return paths


def list_datasets(labels=None, labeling_levels=None, types=None, config=None, *,
                  min_download_mib=None, max_download_mib=None,
                  min_unpacked_mib=None, max_unpacked_mib=None):
    """List matching entries. MiB bounds are inclusive and exclude unknown sizes."""
    ranges = _size_ranges(min_download_mib, max_download_mib, min_unpacked_mib, max_unpacked_mib)
    return _filtered_datasets(config or DEFAULT_CONFIG, labels, labeling_levels, types, ranges)


def _filtered_datasets(config, labels, labeling_levels, types, ranges):
    return [d for d in load_datasets(config)['datasets']
            if matches_filters(d, labels, labeling_levels, types, ranges)]


def download(names, destination=None, config=None, *, extract=False):
    """Make sure the named datasets are on disk and return the folder of each, by name.

    Named datasets can be fetched even when disabled by default. Datasets already in the destination
    are reused. Without a destination they go to the config's root_folder.
    Set extract=True to unpack saved sources. A nonempty dataset folder blocks downloads.
    Unexpected source sets are reported and omitted from the result.
    """
    if isinstance(names, str):
        names = [names]
    names = list(names)
    data = load_datasets(config or DEFAULT_CONFIG)
    entries = {d['name']: d for d in data['datasets']}
    unknown = [name for name in names if name not in entries]
    if unknown:
        raise ValueError(f'Unknown dataset(s) {", ".join(unknown)}. '
                         f'Available: {", ".join(entries)}')
    root_folder = Path(destination or data['root_folder']).expanduser()
    return fetch_datasets([entries[name] for name in dict.fromkeys(names)], root_folder,
                          data.get('local_copy_folder'), extract=extract)


def main(dest_base_folder, yaml_file, only_datasets=None, labels=None, labeling_levels=None,
         types=None, size_ranges=(), *, extract=False):
    """
    Downloads datasets and optionally extracts them to the specified base folder.

    Args:
        dest_base_folder (str): The base folder where datasets should be downloaded.
        yaml_file (str): Path to the YAML file containing dataset information.
        only_datasets (list): Names of the datasets to fetch. Nothing else is fetched.
            None (the default) falls back to
            the flags: every entry marked `download: true`.
        labels (list): Keep only entries whose `labels` is one of these ('true', 'false',
            'partial'). None keeps all.
        labeling_levels (list): Keep only entries whose `labeling_level` is one of these ('line',
            'sequence', 'time-window'). None keeps all.
        types (list): Keep only entries whose `type` is one of these ('raw', 'parsed-all',
            'parsed-template-id-only', 'parsed-template-only'). None keeps all.
    """
    data = load_datasets(yaml_file)
    root_folder = os.path.expanduser(dest_base_folder or data['root_folder'])
    local_copy_folder = data.get('local_copy_folder')

    available = [dataset['name'] for dataset in data['datasets']]
    if only_datasets is not None:
        # Validate the names up front. A misspelled name matches no entry, so without this the
        # script would exit 0 having downloaded nothing - indistinguishable from success.
        unknown = [name for name in only_datasets if name not in available]
        if unknown:
            raise SystemExit(
                f'Unknown dataset(s) {", ".join(unknown)} in {yaml_file}.\n'
                f'Available: {", ".join(available)}')
        only_datasets = set(only_datasets)
        ignored = len(available) - len(only_datasets)
        print(f'Downloading only: {", ".join(sorted(only_datasets))} '
              f'({ignored} other dataset(s) in {yaml_file} ignored).')
    if labels is not None or labeling_levels is not None or types is not None or size_ranges:
        matching = [d['name'] for d in data['datasets']
                    if matches_filters(d, labels, labeling_levels, types, size_ranges)]
        print(f'Filters match: {", ".join(matching) if matching else "nothing"}.')

    selected = []
    for dataset in data['datasets']:
        name = dataset['name']
        if not matches_filters(dataset, labels, labeling_levels, types, size_ranges):
            if only_datasets is not None and name in only_datasets:
                print(f'{name} was requested by name but does not match the filters. Skipping it.')
            continue
        if only_datasets is not None:
            if name not in only_datasets:
                continue
            if not dataset.get('download', True):
                print(f'{name} has download: false but was requested by name. Downloading it.')
        elif not dataset.get('download', True):
            print(f'Skipping download for {name}.')
            continue
        archive = dataset.get('local_archive')
        if only_datasets is None and archive and not os.path.exists(os.path.expanduser(archive)):
            # Needs a download by hand, which someone fetching everything did not ask for. A copy
            # in local_copy_folder or an earlier run still counts.
            roots = [Path(root_folder)]
            if local_copy_folder:
                roots.append(Path(local_copy_folder).expanduser())
            if not any(_occupied(root / name) or _occupied(root / 'archives' / name)
                       for root in roots):
                print(f'Skipping {name}: it must be downloaded by hand from '
                      f'{dataset.get("source_url") or "its publisher"} to {archive}.')
                continue
        selected.append(dataset)

    try:
        fetch_datasets(selected, root_folder, local_copy_folder,
                       extract=extract)
    except DownloadError as e:
        raise SystemExit(str(e))

def cli():
    parser = argparse.ArgumentParser(
        description='Save datasets in archives/<name>/ without unpacking by default.',
        epilog='Without --datasets, enabled datasets matching the filters are downloaded. '
               'Datasets requiring a manual download are skipped if unavailable. '
               'Allow ~9 GiB for downloads and ~150 GiB more for extraction. Use --list to see the names and '
               '--datasets to fetch only the ones you want.')
    parser.add_argument('--extract', '-extract', action='store_true',
                        help='Unpack complete sources into <name>/. Download first if both folders are empty. '
                             'The originals stay in archives/<name>/.')
    parser.add_argument('--location', type=str, help='The base folder where datasets should be downloaded. This overrides the location in the YAML file.')
    parser.add_argument('--config', type=str,
                         default=str(DEFAULT_CONFIG),
                         help='Path to the YAML file containing dataset information. '
                              'Defaults to the datasets.yml in this package.')
    parser.add_argument('--datasets', '--dataset', nargs='+', metavar='NAME', dest='datasets',
                        help='Download only these datasets, by name (e.g. --datasets hdfs '
                             'bgl).')
    parser.add_argument('--labels', nargs='+', choices=LABELS_CHOICES, metavar='VALUE',
                        help='Download only datasets whose labels field is one of these: '
                             f'{", ".join(LABELS_CHOICES)} (e.g. --labels true).')
    parser.add_argument('--labeling-level', nargs='+', choices=LABELING_LEVEL_CHOICES,
                        metavar='LEVEL', dest='labeling_levels',
                        help='Download only datasets labelled at one of these levels: '
                             f'{", ".join(LABELING_LEVEL_CHOICES)}. Unlabelled datasets have no '
                             'level, so this excludes them.')
    parser.add_argument('--type', nargs='+', choices=TYPE_CHOICES, metavar='TYPE', dest='types',
                        help='Download only datasets of these types: '
                             f'{", ".join(TYPE_CHOICES)} (e.g. --type raw).')
    for kind in ('download', 'unpacked'):
        for bound, description in [('min', 'at least'), ('max', 'at most')]:
            parser.add_argument(f'--{bound}-{kind}-mib', type=float, metavar='MIB',
                                help=f'Keep datasets with a known {kind} size of {description} '
                                     'this many MiB per dataset.')
    parser.add_argument('--list', action='store_true',
                        help='List datasets matching the filters without downloading anything.')
    parser.add_argument('--json', action='store_true', help='Print --list as a JSON array.')
    args = parser.parse_args()
    if args.json and not args.list:
        parser.error('--json requires --list')
    try:
        ranges = _size_ranges(args.min_download_mib, args.max_download_mib,
                              args.min_unpacked_mib, args.max_unpacked_mib)
    except ValueError as exc:
        parser.error(str(exc))
    if args.list:
        entries = _filtered_datasets(args.config, args.labels, args.labeling_levels, args.types, ranges)
        if args.datasets:
            entries = [d for d in entries if d['name'] in args.datasets]
        if args.json:
            print(json.dumps(entries, indent=2))
            return
        print(f'Datasets in {args.config}:')
        for dataset in entries:
            dataset_labels, dataset_level = label_info(dataset)
            state = '' if dataset.get('download', True) else '  (download: false)'
            print(f'  {dataset["name"]:<24} type: {dataset.get("type") or "-":<24} '
                  f'labels: {dataset_labels:<8} '
                  f'level: {dataset_level or "-":<11}{state}'.rstrip())
        return
    main(args.location, args.config, args.datasets, args.labels, args.labeling_levels,
         args.types, ranges, extract=args.extract)

if __name__ == '__main__':
    cli()
