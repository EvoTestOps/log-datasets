import contextlib
import functools
import gzip
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import py7zr
import requests
import yaml

from log_datasets import DownloadError, download, download_data, list_datasets
from log_datasets.download_data import (
    DEFAULT_CONFIG, LABELING_LEVEL_CHOICES, LABELS_CHOICES, TYPE_CHOICES, cli, main,
)


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class DownloadTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.served, self.out = self.root / "served", self.root / "out"
        self.served.mkdir()
        self.cache = self.out / "archives"

        payload = self.root / "a.log"
        payload.write_text("hello\n")
        with zipfile.ZipFile(self.served / "z.zip", "w") as f:
            f.write(payload, "a.log")
        with tarfile.open(self.served / "t.tar.gz", "w:gz") as f:
            f.add(payload, "a.log")
        with py7zr.SevenZipFile(self.served / "s.7z", "w") as f:
            f.write(payload, "a.log")
        (self.served / "a.gz").write_bytes(gzip.compress(b"hello\n"))
        (self.served / "a.log").write_text("hello\n")

        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     functools.partial(Handler, directory=self.served))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/"

        for redirect in (contextlib.redirect_stdout(io.StringIO()),
                         contextlib.redirect_stderr(io.StringIO())):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def config(self, *entries, **settings):
        path = self.root / "config.yml"
        path.write_text(yaml.safe_dump({"root_folder": str(self.out), "datasets": list(entries),
                                        **settings}))
        return path

    def entry(self, name, *files, **fields):
        return {"name": name, "urls": [self.url + f for f in files], **fields}

    def test_every_archive_type_is_unpacked_and_retained(self):
        files = ["z.zip?download=1", "t.tar.gz", "s.7z", "a.gz", "a.log"]
        names = [f"d{i}" for i in range(len(files))]
        config = self.config(*(self.entry(n, f) for n, f in zip(names, files)))
        paths = download(names, config=config, extract=True)
        for name, filename in zip(names, files):
            self.assertTrue((self.cache / name / filename.split("?")[0]).is_file())
            self.assertEqual(paths[name], self.out / name)
            self.assertEqual([p.name for p in paths[name].iterdir()], ["a.log"])
            self.assertEqual((paths[name] / "a.log").read_text(), "hello\n")

    def test_download_only_and_offline_reuse(self):
        files = ["z.zip", "t.tar.gz", "s.7z", "a.gz", "a.log"]
        config = self.config(self.entry("mixed", "z.zip?download=1", *files[1:]))
        cache = self.out / "archives" / "mixed"
        self.assertEqual(download("mixed", config=config), {"mixed": cache})
        self.assertFalse((self.out / "mixed").exists())
        self.assertEqual(sorted(p.name for p in cache.iterdir()), sorted(files))
        with mock.patch("requests.get", side_effect=AssertionError("unexpected network call")):
            download("mixed", config=config)
            paths = download("mixed", config=config, extract=True)
        self.assertEqual((paths["mixed"] / "a.log").read_text(), "hello\n")
        for filename in files:
            self.assertEqual((cache / filename).read_bytes(), (self.served / filename).read_bytes())

    def test_unexpected_or_incomplete_sources_block_both_modes(self):
        config = self.config(self.entry("mixed", "z.zip", "a.log"))
        cache = self.cache / "mixed"
        cache.mkdir(parents=True)
        (cache / "z.zip").write_bytes((self.served / "z.zip").read_bytes())
        with mock.patch("requests.get") as request, mock.patch.object(download_data, "unpack_or_copy") as unpack:
            for filename in ["backup.xz", "z.gz", ".hidden"]:
                backup = cache / filename
                backup.write_bytes(b"keep")
                for extract in [False, True]:
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(download("mixed", config=config, extract=extract), {})
                    self.assertIn("missing a.log", out.getvalue())
                    self.assertIn("unexpected " + filename, out.getvalue())
                    self.assertEqual(backup.read_bytes(), b"keep")
                backup.unlink()
            self.assertEqual(download("mixed", config=config, extract=True), {})
            (cache / "a.log").mkdir()
            self.assertEqual(download("mixed", config=config, extract=True), {})
            (cache / "a.log").rmdir()
            (cache / "a.log").touch()
            (cache / "extra").touch()
            self.assertEqual(download("mixed", config=config, extract=True), {})
            request.assert_not_called()
            unpack.assert_not_called()
        self.assertFalse((self.out / "mixed").exists())

    def test_nonempty_dataset_blocks_download_and_extraction(self):
        config = self.config(self.entry("one", "z.zip"))
        folder = self.out / "one"
        folder.mkdir(parents=True)
        (folder / "backup.xz").write_bytes(b"keep")
        with mock.patch("requests.get") as request:
            for extract in [False, True]:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(download("one", config=config, extract=extract), {"one": folder})
                self.assertIn("nonempty", out.getvalue())
            request.assert_not_called()
        self.assertFalse(self.cache.exists())
        self.assertEqual((folder / "backup.xz").read_bytes(), b"keep")

    def test_cli_reports_conflict_and_continues(self):
        config = self.config(self.entry("one", "z.zip"), self.entry("two", "z.zip"))
        (self.cache / "one").mkdir(parents=True)
        (self.cache / "one/backup.gz").touch()
        (self.cache / "two").mkdir()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            main(None, config, extract=True)
        self.assertIn("Skipping one", out.getvalue())
        self.assertIn("backup.gz", out.getvalue())
        self.assertFalse((self.out / "one").exists())
        self.assertTrue((self.out / "two/a.log").is_file())

    def test_cached_github_folders(self):
        def clone(url, dest):
            for folder in ("first", "second"):
                path = Path(dest) / folder
                path.mkdir(parents=True)
                (path / "data").write_text(folder)

        base = "https://github.com/example/logs/tree/main/"
        config = self.config({"name": "git", "urls": [base + "first/", base + "second/"]})
        with mock.patch.object(download_data, "clone_github_repo", side_effect=clone) as fetch:
            download("git", config=config)
            path = download("git", config=config, extract=True)["git"]
            fetch.assert_called_once()
        self.assertEqual((path / "second/data").read_text(), "second")

    def test_archive_cli_modes_and_existing_dataset(self):
        config = self.config(self.entry("one", "z.zip"), self.entry("two", "a.gz"))
        args = ["cli", "--config", str(config), "--datasets"]
        with mock.patch.object(sys, "argv", args + ["one"]):
            cli()
        self.assertFalse((self.out / "one").exists())
        self.assertTrue((self.cache / "one/z.zip").is_file())
        (self.served / "z.zip").unlink()
        with mock.patch.object(sys, "argv", args + ["one", "two", "-extract"]):
            cli()
        self.assertEqual((self.out / "one/a.log").read_text(), "hello\n")
        self.assertTrue((self.cache / "one/z.zip").exists())
        self.assertTrue((self.cache / "two/a.gz").exists())
        (self.out / "two/a.log").write_text("edited")
        with mock.patch.object(sys, "argv", args + ["two", "--extract"]):
            cli()
        self.assertEqual((self.out / "two/a.log").read_text(), "edited")

    def test_failed_transfer_and_failed_extraction(self):
        config = self.config(self.entry("broken", "a.log", "broken.zip"))
        with self.assertRaises(DownloadError):
            download("broken", config=config)
        self.assertEqual(list((self.out / "archives").iterdir()), [])
        (self.served / "broken.zip").write_bytes(b"bad")
        with self.assertRaises(DownloadError):
            download("broken", config=config, extract=True)
        self.assertFalse((self.out / "broken").exists())
        self.assertEqual((self.out / "archives/broken/broken.zip").read_bytes(), b"bad")

    def test_retained_manual_archive(self):
        archive = self.served / "z.zip"
        config = self.config({"name": "manual", "local_archive": str(archive)})
        download("manual", config=config)
        archive.unlink()
        main(None, config, extract=True)
        self.assertEqual((self.out / "manual/a.log").read_text(), "hello\n")

    def test_only_named_datasets_go_to_the_destination(self):
        config = self.config(self.entry("one", "a.log", download=False), self.entry("two", "a.log"))
        download("one", destination=self.root / "other", config=config)
        self.assertEqual([p.name for p in (self.root / "other/archives").iterdir()], ["one"])
        self.assertFalse(self.out.exists())

    def test_unknown_name(self):
        config = self.config(self.entry("one", "a.log"))
        with self.assertRaisesRegex(ValueError, "nope"):
            download(["one", "nope"], config=config)
        with self.assertRaisesRegex(SystemExit, "nope"):
            main(None, config, ["nope"])
        self.assertFalse(self.out.exists())

    def test_failure_leaves_nothing_and_is_retried(self):
        config = self.config(self.entry("bad", "a.log", "late.log"), self.entry("good", "a.log"))
        with self.assertRaisesRegex(DownloadError, "bad"):
            download(["bad", "good"], config=config)
        self.assertEqual([p.name for p in self.cache.iterdir()], ["good"])
        with self.assertRaises(SystemExit) as raised:
            main(None, config)
        self.assertNotIn(raised.exception.code, (0, None))

        (self.served / "late.log").write_text("now here\n")
        path = download(["bad"], config=config)["bad"]
        self.assertEqual(sorted(p.name for p in path.iterdir()), ["a.log", "late.log"])

    def test_keyboard_interrupt_cleans_up_download_and_allows_retry(self):
        config = self.config(self.entry("one", "a.log"))

        def interrupted_chunks(chunk_size):
            yield b"hel"
            raise KeyboardInterrupt

        with mock.patch("requests.Response.iter_content", side_effect=interrupted_chunks):
            with self.assertRaises(KeyboardInterrupt):
                download("one", config=config)

        self.assertFalse((self.cache / "one").exists())
        self.assertFalse((self.cache / ".one.partial").exists())
        path = download("one", config=config)["one"]
        self.assertEqual((path / "a.log").read_text(), "hello\n")

    def test_abandoned_partial_folder_is_replaced(self):
        config = self.config(self.entry("one", "a.log"))
        partial = self.cache / ".one.partial"
        partial.mkdir(parents=True)
        (partial / "a.log").write_text("hel")
        (partial / "stale.log").touch()

        path = download("one", config=config)["one"]
        self.assertFalse(partial.exists())
        self.assertEqual(list(path.iterdir()), [path / "a.log"])
        self.assertEqual((path / "a.log").read_text(), "hello\n")

    def test_corrupt_archive_fails(self):
        (self.served / "broken.zip").write_text("not a zip")
        with self.assertRaises(DownloadError):
            download(["x"], config=self.config(self.entry("x", "broken.zip")), extract=True)
        self.assertFalse((self.out / "x").exists())
        self.assertTrue((self.cache / "x/broken.zip").exists())

    def test_existing_dataset_is_kept_but_empty_folder_is_not(self):
        config = self.config(self.entry("full", "a.log"), self.entry("empty", "a.log"))
        (self.out / "full").mkdir(parents=True)
        (self.out / "full" / "mine").touch()
        (self.out / "empty").mkdir()
        paths = download(["full", "empty"], config=config, extract=True)
        self.assertEqual([p.name for p in paths["full"].iterdir()], ["mine"])
        self.assertEqual([p.name for p in paths["empty"].iterdir()], ["a.log"])

    def test_local_archive(self):
        archive = self.served / "z.zip"
        here = {"name": "here", "local_archive": str(archive)}
        missing = {"name": "missing", "local_archive": str(self.root / "no.zip")}
        config = self.config(here, missing)
        main(None, config, extract=True)
        self.assertEqual([p.name for p in self.cache.iterdir()], ["here"])
        self.assertTrue(archive.exists())
        with self.assertRaisesRegex(DownloadError, "by hand"):
            download(["missing"], config=config)

    def test_duplicate_source_names_fail_before_download_or_reuse(self):
        config = self.config(self.entry("one", "first/z.zip", "second/z.zip?download=1"))
        with mock.patch("requests.get") as request:
            for cached in (False, True):
                if cached:
                    (self.cache / "one").mkdir(parents=True)
                    (self.cache / "one/z.zip").write_bytes((self.served / "z.zip").read_bytes())
                for extract in (False, True):
                    with self.assertRaisesRegex(DownloadError, "Duplicate source filename for one: z.zip"):
                        download("one", config=config, extract=extract)
            request.assert_not_called()
        self.assertFalse((self.out / "one").exists())

    def test_local_copy_folder(self):
        master = self.root / "master"
        archive = (self.served / "z.zip").read_bytes()
        for layout in ("unpacked", "archives-only", "both", "neither"):
            unpacked = layout in ("unpacked", "both")
            archived = layout in ("archives-only", "both")
            if unpacked:
                (master / layout).mkdir(parents=True)
                (master / layout / "a.log").write_text("local")
            if archived:
                cache = master / "archives" / layout
                cache.mkdir(parents=True)
                (cache / "z.zip").write_bytes(archive)
            config = self.config(self.entry(layout, "z.zip"), local_copy_folder=str(master))
            for extract in (False, True):
                with self.subTest(layout=layout, extract=extract):
                    dest = self.out / str(extract)
                    with mock.patch("requests.get", wraps=requests.get) as request:
                        paths = download(layout, destination=dest, config=config, extract=extract)
                    self.assertEqual(request.call_count, int(layout == "neither"))
                    folder = dest / layout
                    cache = dest / "archives" / layout
                    if unpacked and (extract or not archived):
                        self.assertEqual(paths[layout], folder)
                        self.assertEqual((folder / "a.log").read_text(), "local")
                        self.assertFalse(cache.exists())
                    else:
                        self.assertEqual(paths[layout], folder if extract else cache)
                        self.assertEqual((cache / "z.zip").read_bytes(), archive)
                        if extract:
                            self.assertEqual((folder / "a.log").read_text(), "hello\n")
                        else:
                            self.assertFalse(folder.exists())

    def test_main_honours_flags_and_filters(self):
        config = self.config(self.entry("off", "a.log", download=False, labels=True),
                             self.entry("yes", "a.log", labels=True),
                             self.entry("no", "a.log", labels=False))
        main(None, config, labels=["true"])
        self.assertEqual([p.name for p in self.cache.iterdir()], ["yes"])

    def test_size_limits_for_listing_and_download(self):
        config = self.config(
            self.entry("small", "a.log", download_mib=0.1, unpacked_mib=5),
            self.entry("match", "a.log", download_mib=0.5, unpacked_mib=10),
            self.entry("large", "a.log", download_mib=0.5, unpacked_mib=11),
            self.entry("unknown", "a.log", download_mib=None, unpacked_mib=5),
            self.entry("missing", "a.log", download_mib=0.5))
        entries = list_datasets(config=config, min_download_mib=0.5, max_download_mib=0.5,
                                min_unpacked_mib=5, max_unpacked_mib=10)
        self.assertEqual([d["name"] for d in entries], ["match"])
        self.assertEqual(len(list_datasets(config=config, max_unpacked_mib=5)), 2)
        args = ["cli", "--config", str(config), "--min-download-mib", "0.5",
                "--max-unpacked-mib", "10"]
        with mock.patch.object(sys, "argv", args + ["--list", "--json"]):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cli()
        self.assertEqual(json.loads(out.getvalue()), entries)
        with mock.patch.object(sys, "argv", args):
            cli()
        self.assertEqual(list(self.cache.iterdir()), [self.cache / "match"])

    def test_command_line(self):
        config = self.config(self.entry("one", "a.log"), self.entry("two", "a.log"))
        with mock.patch.object(sys, "argv", ["x", "--config", str(config), "--datasets", "two",
                                             "--location", str(self.root / "cli")]):
            cli()
        self.assertEqual([p.name for p in (self.root / "cli/archives").iterdir()], ["two"])


class RetryTest(unittest.TestCase):
    """Server problems, with the waits between attempts skipped."""

    def setUp(self):
        test = self
        self.answers, self.agents = [], []  # what the server does next, and who asked

        class Scripted(Handler):
            def do_GET(self):
                test.agents.append(self.headers["User-Agent"])
                answer = test.answers.pop(0)
                if answer == "silent":
                    test.done.wait(5)
                    return
                status = 200 if answer in ("ok", "stalls") else answer
                body = b"hello\n"
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[:2] if answer == "stalls" else body)
                if answer == "stalls":
                    self.wfile.flush()
                    test.done.wait(5)

        self.done = threading.Event()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Scripted)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.done.set)
        self.url = f"http://127.0.0.1:{server.server_port}/a.log"
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = temp.name
        patcher = mock.patch.object(download_data.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)
        for redirect in (contextlib.redirect_stdout(io.StringIO()),
                         contextlib.redirect_stderr(io.StringIO())):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def waits(self):
        return [call.args[0] for call in self.sleep.call_args_list]

    def test_overloaded_server_is_retried(self):
        self.answers = [500, 503, 504, "ok"]
        path = download_data.download_file(self.url, self.out)
        self.assertEqual(Path(path).read_text(), "hello\n")
        self.assertEqual(self.waits(), [60, 120, 300])

    def test_gives_up_after_the_last_attempt(self):
        self.answers = [504] * 5
        with self.assertRaisesRegex(requests.HTTPError, "504"):
            download_data.download_file(self.url, self.out)
        self.assertEqual(len(self.agents), 4)

    def test_refusals_are_not_retried(self):
        for status in (403, 404, 429):
            with self.subTest(status=status):
                self.answers, self.agents = [status], []
                with self.assertRaisesRegex(requests.HTTPError, str(status)):
                    download_data.download_file(self.url, self.out)
                self.assertEqual(len(self.agents), 1)
        self.assertEqual(self.waits(), [])

    def test_timeouts_are_retried(self):
        # "stalls" times out halfway, so this also checks that the partial file is replaced.
        self.answers = ["silent", "stalls", "ok"]
        with mock.patch.object(download_data, "TIMEOUT", 0.3):
            path = download_data.download_file(self.url, self.out)
        self.assertEqual(Path(path).read_text(), "hello\n")
        self.assertEqual(self.waits(), [60, 120])

    def test_identifies_itself(self):
        self.answers = ["ok"]
        download_data.download_file(self.url, self.out)
        self.assertRegex(self.agents[0], r"^log-datasets/\d")


class PackagedListTest(unittest.TestCase):
    def test_invalid_size_bounds(self):
        for limit in (-1, float("inf"), float("nan")):
            with self.assertRaises(ValueError):
                list_datasets(max_download_mib=limit)
        args = ["cli", "--min-unpacked-mib", "10", "--max-unpacked-mib", "5"]
        with mock.patch.object(sys, "argv", args), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                cli()
            self.assertEqual(error.exception.code, 2)

    def test_json_list_filters_without_downloading(self):
        args = ["cli", "--list", "--json", "--datasets", "hdfs", "bgl", "--labeling-level", "sequence"]
        with mock.patch.object(sys, "argv", args), contextlib.redirect_stdout(io.StringIO()) as out:
            cli()
        hdfs, = json.loads(out.getvalue())
        self.assertEqual(hdfs["name"], "hdfs")
        self.assertEqual(hdfs["label_source"], "preprocessed/anomaly_label.csv")

    def test_json_requires_list(self):
        with mock.patch.object(sys, "argv", ["cli", "--json"]), mock.patch(
                "log_datasets.download_data.main") as fetch:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                cli()
            self.assertEqual(error.exception.code, 2)
            fetch.assert_not_called()

    def test_readme_table_matches_catalogue(self):
        from scripts.update_readme import ROOT, table
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        start = text.index("| Dataset | Labels |")
        self.assertEqual(text[start:text.index("\n\n", start)], "\n".join(table()))

    def test_entries_are_complete(self):
        entries = list_datasets()
        names = [d["name"] for d in entries]
        self.assertEqual(len(names), len(set(names)))
        for d in entries:
            self.assertTrue(d.get("url") or d.get("urls") or d.get("local_archive"), d["name"])

    def test_full_lo2v2_requires_explicit_selection(self):
        with mock.patch("log_datasets.download_data.fetch_datasets") as fetch:
            main(None, DEFAULT_CONFIG)
            defaults = [entry["name"] for entry in fetch.call_args.args[0]]
            self.assertIn("lo2v2", defaults)
            self.assertNotIn("lo2v2-full", defaults)

            main(None, DEFAULT_CONFIG, ["lo2v2-full"])
            selected = fetch.call_args.args[0]
            self.assertEqual([entry["name"] for entry in selected], ["lo2v2-full"])
            self.assertTrue(selected[0]["url"].endswith("/LO2v2.zip?download=1"))

    def test_catalogue_matches_cli_filters(self):
        for entry in list_datasets():
            with self.subTest(dataset=entry["name"]):
                self.assertIn(entry["type"], TYPE_CHOICES)
                labels = str(entry["labels"]).lower()
                self.assertIn(labels, LABELS_CHOICES)
                if labels == "false":
                    self.assertNotIn("labeling_level", entry)
                else:
                    self.assertIn(entry["labeling_level"], LABELING_LEVEL_CHOICES)

    def test_dataset_descriptions(self):
        text = (Path(__file__).resolve().parents[1] / "DATASETS.md").read_text(encoding="utf-8")
        headings = re.findall(r"^## (.+)$", text, re.MULTILINE)
        names = [name.strip() for heading in headings for name in heading.split(",")]
        self.assertCountEqual(names, [entry["name"] for entry in list_datasets()])

    def test_dataset_citations(self):
        bib = DEFAULT_CONFIG.with_suffix(".bib").read_text(encoding="utf-8")
        keys = re.findall(r"^@\w+\s*\{\s*([^,\s]+),", bib, re.MULTILINE)
        cited = set()
        for entry in list_datasets():
            refs = entry.get("citation")
            self.assertTrue(refs, entry["name"])
            for key in [refs] if isinstance(refs, str) else refs:
                self.assertIn(key, keys, entry["name"])
                cited.add(key)
        self.assertCountEqual(keys, cited)

    def test_filters(self):
        names = [d["name"] for d in list_datasets(labels=["true"], labeling_levels=["line"])]
        self.assertIn("bgl", names)
        self.assertNotIn("hdfs", names)

    def test_import_works_without_git_program(self):
        subprocess.run([sys.executable, "-c", "import log_datasets"], check=True,
                       env={**os.environ, "PATH": ""})


if __name__ == "__main__":
    unittest.main()
