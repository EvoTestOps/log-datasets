# log-datasets
This repository has two purposes:

1. To maintain a list of public, labelled log anomaly datasets in [`datasets.yml`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/datasets.yml) and credit their authors in [`datasets.bib`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/datasets.bib).
2. To provide a downloader for all those datasets.

This project aims to cover all labelled datasets for log anomaly detection and includes some unlabelled datasets for testing different log formats.

We share several datasets with [Loghub](https://github.com/logpai/loghub), including BGL and HDFS. We also include datasets that Loghub doesn’t list, such as [LO2v2](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#lo2v2) and [Nezha](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#nezha). Loghub provides download links. With our command-line tool or Python API, you can select datasets by name, data type, label availability or labelling level.

## Install

With [uv](https://docs.astral.sh/uv/), install the command-line tool:

```bash
uv tool install log-datasets
```

To use the Python API, add the package to your project instead:

```bash
uv add log-datasets
```

## List datasets

Use `--list` to preview datasets without downloading anything. You can combine filters.

```bash
log-datasets --list
log-datasets --list --labels true
log-datasets --list --labeling-level sequence
log-datasets --list --type raw
log-datasets --list --max-download-mib 100
log-datasets --list --min-unpacked-mib 1024
log-datasets --list --labels true --max-download-mib 100
```

## Download datasets

Remove `--list` from a filter example to download matching datasets enabled by default. You can also request
specific datasets by name.

```bash
log-datasets --labels true --max-download-mib 100
log-datasets --datasets hdfs bgl
log-datasets --datasets bgl --location ./data
log-datasets --config my_datasets.yml
```

By default, `log-datasets` saves the original downloads under `<destination>/archives/<name>/`
without unpacking them. The destination defaults to `~/Datasets`. Running the command without
arguments downloads the enabled datasets. Check [disk space](#disk-space) first.

### Extract datasets

Use `--extract` (also accepted as `-extract`) to prepare datasets under `<destination>/<name>/`.
The downloader checks both folders before downloading anything.

| Existing contents | Default | With `--extract` |
|---|---|---|
| Both folders absent or empty | Download | Download and extract |
| Only `archives/<name>/` contains the exact expected sources | Reuse saved sources | Extract from disk |
| Missing, extra or renamed sources in a nonempty archive folder | Report and skip | Report and skip |
| Anything in `<name>/` | Skip download | Skip download and extraction |

The source check compares top-level names and file or directory types. It does not verify
checksums or inspect archive contents. A backup such as `archives/bgl/BGL.log.xz` in place
of `BGL.zip` prevents both download and extraction. Hidden files count too.

```bash
# Download enabled datasets that have no local files
log-datasets

# Extract BGL and HDFS from disk or download first if both folders are empty
log-datasets --extract --datasets bgl hdfs

# Download and extract Liberty in a new location in one step
log-datasets --extract --datasets liberty --location ./data
```

You can move `~/Datasets/bgl/` elsewhere and recreate it from `~/Datasets/archives/bgl/`
with `log-datasets --extract --datasets bgl`. To start a fresh download, move any existing
contents out of both folders first.

Plain files and selected GitHub folders are stored as supplied and copied when you use
`--extract`. Manually downloaded archives are copied from their configured location.

In a custom config, give each URL within a dataset a unique filename or folder name.
Query parameters do not distinguish files. Set `local_copy_folder` to an existing collection
to copy data into an empty destination. By default, the downloader prefers saved archives
and falls back to copying the extracted folder. With `--extract`, it prefers the extracted
folder and otherwise copies and unpacks the archives.

## Using it in your project

Add it as an optional dependency and import it only where you download:

```toml
[project.optional-dependencies]
download = ["log-datasets>=0.2"]
```

```python
from log_datasets import download, list_datasets

names = [d["name"] for d in list_datasets(labels=["true"], max_download_mib=100)]
sources = download(["hdfs", "bgl"], destination="~/Datasets")
sources["hdfs"]  # Path to ~/Datasets/archives/hdfs
paths = download("hdfs", extract=True)
paths["hdfs"]  # Path to ~/Datasets/hdfs
```

If only the dataset folder is populated, `download()` returns that folder as found.
A source mismatch is reported and the skipped dataset is omitted from the result.
Other datasets continue normally.

`download()` raises `ValueError` for an unknown name and `DownloadError` if any dataset fails. The
command exits with a non-zero code in both cases. The other datasets are still processed. If a server has a temporary problem, the file is
tried up to three more times, after 1, 2 and 5 minutes.

## The dataset list

See [Dataset descriptions](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md) for details about each dataset.

For scripts and agents, `--list --json` returns the same dataset records as Python’s
`list_datasets()`. Both include opt-in entries. Check `download` before selecting defaults
and `requires` for extra tools or manual steps. The sizes `download_mib` and `unpacked_mib`
are estimates in MiB. A `null` size means unknown.

Use `--min-download-mib` and `--max-download-mib` for transfer size, or
`--min-unpacked-mib` and `--max-unpacked-mib` for disk space. You can combine them.
Limits include both endpoints and apply to each dataset separately. A size filter skips
datasets with an unknown value for that size. These estimates do not enforce a total budget.

## Disk space

Allow **~9 GiB for downloads** and **~150 GiB more** if you extract all enabled datasets. Liberty, Spirit
and Thunderbird account for 97 GB of the unpacked total and lo2v1 and lo2v2 for another 31 GB — set
`download: false` on those five and the remaining unpacked data fits in 22 GB, 8.9 GB of it openstack-seq-labels-19.

The default `lo2v2` download is a subset. To download the full archive, run
`log-datasets --datasets lo2v2-full`.

Sizes are approximate and use binary units (MB = MiB, GB = GiB). Line counts are for the
log files as downloaded.

This table is generated from [`datasets.yml`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/datasets.yml). To update it, edit the YAML file and run `python scripts/update_readme.py`.

| Dataset | Labels | Data type | Download | Unpacked | Lines |
|---|---|---|---|---|---|
| [iot23](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#iot23) | true | raw | 2.8 MB | 2.8 MB | 23,145 connections + 9 header lines |
| [hadoop](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#hadoop) | true | raw | 3.3 MB | 47 MB | 394,308 |
| [bgl](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#bgl) | true | raw | 55 MB | 709 MB | 4,747,963 |
| [ait_ads](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#ait_ads) | true | raw | 92 MB | 2.7 GB | 2,655,821 |
| [hdfs](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#hdfs) | true | raw | 178 MB | 1.7 GB | 11,175,629 |
| [nezha](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#nezha) | true | raw | 335 MB clone | 2.8 GB | 4,230,907 in the log files |
| [liberty](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#liberty-spirit-thunderbird) | true | raw | 641 MB | 29.5 GB | 265,569,231 |
| [openstack-seq-labels-19](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#openstack-seq-labels-19) | true | raw | 780 MB | 8.9 GB | 17,483,897 in the service and workload logs |
| [spirit](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#liberty-spirit-thunderbird) | true | raw | 864 MB | 37.3 GB | 272,298,969 |
| [lo2v1](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#lo2v1) | true | raw | 1 GB | 16.4 GB | not counted; 37,800 log files |
| [thunderbird](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#liberty-spirit-thunderbird) | true | raw | 1.9 GB | 29.7 GB | 211,212,192 |
| [lo2v2](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#lo2v2) | true | raw | 2.7 GB | 15 GB | 103,140,992 |
| [lo2v2-full](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#lo2v2-full) | true | raw | 61 GB (opt-in) | 640 GB | not counted |
| [adfa](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#adfa) | true | parsed | 2.3 MB | 8.8 MB | 5,951 traces, 2,747,550 syscall ids |
| [awsctd](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#awsctd) | true | parsed | 9.7 MB | 559 MB | 592,505 traces, 174,847,810 syscall ids |
| [logevol](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#logevol) | true | parsed | 56 MB | 392 MB, by hand | not counted |
| [openstack-line-labels-22](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#openstack-line-labels-22) | true | parsed | 78 MB | 78 MB | 217,534 rows + 1 header |
| [loghub_sample_csv](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#loghub_sample_csv) | partial | parsed | 6.1 MB | 6.1 MB | 32,000 rows + 16 headers |
| [security_datasets](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#security_datasets) | false | raw | 13 KB | 180 KB | 118 |
| [syslog](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#syslog) | false | raw | 6 MB | 88 MB | 797,996 |
| [nginx_json](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#nginx_json) | false | raw | 12 MB | 12 MB | 51,462 |
| [iis](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#iis) | false | raw | 16 MB | 16 MB | 55,826 requests + 12 directive lines |
| [logfmt](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#logfmt) | false | raw | 22 MB | 22 MB | 56,100 |
| [zeek](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#zeek) | false | raw | 44 MB | 215 MB | 1,474,104 records + 315 header lines |
| [access_log](https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md#access_log) | false | raw | 267 MB, by hand | 3.3 GB | 10,365,152 |

### Download times

For reference, these are the times from one test run in December 2026, on a 300 Mbit/s fibre connection in
Finland. They cover the download only, not unpacking.

| Dataset | Download | Time | Average speed |
|---|---|---|---|
| lo2v2 | 2.7 GB | 32 min | 1.5 MB/s |
| thunderbird | 1.9 GB | 19 min | 1.7 MB/s |
| lo2v1 | 1 GB | 12 min | 1.4 MB/s |
| spirit | 864 MB | 28 s | 31 MB/s |
| openstack-seq-labels-19 | 780 MB | 24 s | 32 MB/s |
| liberty | 641 MB | 53 s | 12 MB/s |
| nezha | 335 MB | 48 s (git clone) | 7 MB/s |
| hdfs | 178 MB | 1 min 50 s | 1.6 MB/s |
| ait_ads | 92 MB | 1 min 11 s | 1.3 MB/s |
| logevol | 56 MB | 6 s | 9 MB/s |
| bgl | 55 MB | 1 min 2 s | 0.9 MB/s |

The other enabled datasets took a few seconds each, except `access_log`, which is downloaded by hand and was not timed.
The same connection reached about 30 MB/s for some datasets, so the slow ones were probably limited on the server side.
Everything from Zenodo (lo2v1, lo2v2, hdfs, ait_ads and bgl above) came at 1–2 MB/s. Speeds can vary between runs.

## Contributing

To add a dataset, follow the existing examples in [`datasets.yml`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/datasets.yml)
and [`datasets.bib`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/datasets.bib). If the download needs special handling,
follow the examples in [`download_data.py`](https://github.com/EvoTestOps/log-datasets/blob/main/log_datasets/download_data.py).

Run `python scripts/update_readme.py` to refresh the dataset table after editing the catalogue.

## Tests

```
uv run python -m unittest discover tests
```

The download tests use small sample files and never fetch real datasets. They automatically
start and stop a temporary server that only accepts connections from your computer.

The installation test builds the package and installs it in a temporary Python environment.
It requires `uv` and may need internet access to fetch dependencies.

To test the real downloads, run [`full_download.py`](https://github.com/EvoTestOps/log-datasets/blob/main/tests/full_download.py). It downloads each
enabled dataset, checks its file count, size and (where known) line count, and deletes it before
the next one. It downloads about 9 GB, can take hours and needs up to 40 GB of free disk space:

```
uv run python tests/full_download.py --location ~/some_folder
```

## History
Split out of [LogLead](https://github.com/EvoTestOps/LogLead), which has the earlier commit history.
