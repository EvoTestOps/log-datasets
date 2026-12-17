import json
import math
import os
import requests
import argparse
import yaml
import shutil
import tarfile
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from zipfile import ZipFile
import gzip
from tqdm import tqdm

DEFAULT_CONFIG = Path(__file__).with_name('datasets.yml')

try:
    VERSION = version('log-dataset-downloader')
except PackageNotFoundError:  # run from a source folder that is not installed
    VERSION = 'unknown'
# Zenodo asks automated clients to identify themselves and may block the 'python-requests' default.
USER_AGENT = f'log-dataset-downloader/{VERSION}'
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
    filename = url.split('/')[-1].split('?')[0]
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
            # The extraction filter arrived in Python 3.12; this project still supports 3.9.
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

        # If the github link already points to a single file, we don't need a temp folder
        file_extensions = ['.zip', '.gz', '.7z', '.tar', '.rar', '.csv', '.txt']
        if 'github.com' in url and not any(url.lower().endswith(ext) for ext in file_extensions):
            repo_url, folder_path = transform_github_url(url)
            last_folder_name = folder_path.split('/')[-1]
            full_dest_folder = os.path.join(dest_folder, last_folder_name)
            temp_repo_folder = os.path.join(dest_folder, 'temp_repo')
            
            # Clone the repository if not already cloned
            if repo_url not in cloned_repos:
                cloned_repos[repo_url] = temp_repo_folder
                clone_github_repo(repo_url, temp_repo_folder)
            
            # Move the specific folder to the destination
            move_github_folder(temp_repo_folder, folder_path, full_dest_folder)
        else:
            print(f'Downloading {url} into {dest_folder}')
            file_path = download_file(url, dest_folder)
            if file_path.endswith('.zip'):
                unzip_file(file_path, dest_folder)
                os.remove(file_path)  # Remove the zip after extraction
            elif is_tar(file_path):
                untar_file(file_path, dest_folder)
                os.remove(file_path)  # Remove the tarball after extraction
            elif file_path.endswith('.gz'):
                ungzip_file(file_path, dest_folder)
                os.remove(file_path)  # Remove the gz after extraction
            elif file_path.endswith('.7z'):
                un7z_file(file_path, dest_folder)
                os.remove(file_path)  # Remove the 7z after extraction
            # else: a bare file (no archive extension) - it's already the payload in its
            # final place, so leave it. Removing it unconditionally here used to delete the
            # only copy of any dataset shipped as a plain file (e.g. nginx_json).

    # Clean up cloned repositories
    for repo_url, repo_folder in cloned_repos.items():
        shutil.rmtree(repo_folder)

def extract_local_archive(name, archive, dest_folder, source_url=None):
    """
    Unpacks a dataset from an archive already on disk, for datasets this script cannot fetch.

    Some datasets are served only to a logged-in account - Kaggle is the usual case - so there is
    no URL to GET. The YAML entry then carries `local_archive` pointing at a copy the user
    downloaded by hand, and optionally `source_url` saying where to get it. The archive is only
    read: unlike a downloaded one it is never removed, because it is the user's file and this
    script did not put it there.

    Args:
        name (str): The name of the dataset.
        archive (str): Path to the local archive, '~' allowed.
        dest_folder (str): The directory where the contents should be extracted.
        source_url (str, optional): Where the archive can be obtained, quoted if it is missing.
    """
    path = os.path.expanduser(archive)
    if not os.path.exists(path):
        where = f' from {source_url}' if source_url else ''
        raise DownloadError(
            f'Local archive {path} for {name} not found. Download it by hand{where}, put it '
            f'there, and re-run - or set "download: false" for {name} to skip it.')

    os.makedirs(dest_folder, exist_ok=True)
    print(f'Extracting local archive {path} into {dest_folder}')
    if path.endswith('.zip'):
        unzip_file(path, dest_folder)
    elif is_tar(path):
        untar_file(path, dest_folder)
    elif path.endswith('.gz'):
        ungzip_file(path, dest_folder)
    elif path.endswith('.7z'):
        un7z_file(path, dest_folder)
    else:
        shutil.copy2(path, dest_folder)  # not an archive: it is already the payload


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


def fetch_dataset(dataset, root_folder, local_copy_folder=None):
    """Put one dataset under root_folder, or leave nothing there if that fails.

    The work happens in a hidden sibling folder. An existing dataset folder is taken as complete,
    so a half-finished one would otherwise be skipped on every later run.
    """
    name = dataset['name']
    root = Path(root_folder)
    dataset_folder = root / name
    if dataset_folder.exists():
        if any(dataset_folder.iterdir()):
            print(f'Folder {dataset_folder} already exists. Skipping download for {name}.')
            return dataset_folder
        # LogLead's earlier downloader left an empty folder behind when a download failed.
        dataset_folder.rmdir()

    partial = root / f'.{name}.partial'
    if partial.exists():
        shutil.rmtree(partial)
    partial.mkdir(parents=True)
    try:
        source = Path(local_copy_folder).expanduser() / name if local_copy_folder else None
        if source and source.exists():
            copy_local_dataset(name, str(source), str(partial))
        else:
            if source:
                print(f'local_copy_folder set but {source} not found; falling back to '
                      f'downloading {name}.')
            if dataset.get('local_archive'):
                extract_local_archive(name, dataset['local_archive'], str(partial),
                                      dataset.get('source_url'))
            else:
                download_all_parts(name, dataset.get('urls') or [dataset.get('url')], str(partial))
        partial.rename(dataset_folder)
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    return dataset_folder


def fetch_datasets(datasets, root_folder, local_copy_folder=None):
    """Try every dataset before reporting failures, so one dead link does not block the rest."""
    paths, failures = {}, []
    for dataset in datasets:
        name = dataset['name']
        try:
            paths[name] = fetch_dataset(dataset, root_folder, local_copy_folder)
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


def download(names, destination=None, config=None):
    """Make sure the named datasets are on disk and return the folder of each, by name.

    Named datasets can be fetched even when disabled by default. Datasets already in the destination
    are not downloaded again. Without a destination they go to the config's root_folder.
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
                          data.get('local_copy_folder'))


def main(dest_base_folder, yaml_file, only_datasets=None, labels=None, labeling_levels=None,
         types=None, size_ranges=()):
    """
    Downloads and unzips datasets to the specified base folder.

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
            copies = [os.path.join(root_folder, name)]
            if local_copy_folder:
                copies.append(os.path.join(os.path.expanduser(local_copy_folder), name))
            if not any(os.path.exists(copy) for copy in copies):
                print(f'Skipping {name}: it must be downloaded by hand from '
                      f'{dataset.get("source_url") or "its publisher"} to {archive}.')
                continue
        selected.append(dataset)

    try:
        fetch_datasets(selected, root_folder, local_copy_folder)
    except DownloadError as e:
        raise SystemExit(str(e))

def cli():
    parser = argparse.ArgumentParser(
        description='Download datasets to a specified location.',
        epilog='Without --datasets, enabled datasets matching the filters are downloaded. '
               'Datasets requiring a manual download are skipped if unavailable. '
               'Allow ~150 GB unpacked for the default configuration. Use --list to see the names and '
               '--datasets to fetch only the ones you want.')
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
         args.types, ranges)

if __name__ == '__main__':
    cli()
