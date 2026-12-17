"""Regenerate the README dataset table from the bundled catalogue."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
# Absolute, because PyPI shows the README too and relative links do not work there.
DESCRIPTIONS_URL = "https://github.com/EvoTestOps/log-datasets/blob/main/DATASETS.md"


def size(mib):
    if mib is None:
        return "unmeasured"
    if mib < 1:
        return f"{mib * 1024:.0f} KB"
    if mib < 1024:
        return f"{mib:g} MB"
    return f"{mib / 1024:g} GB"


def sort_key(entry):
    labels = [True, "partial", False].index(entry["labels"])
    return labels, entry["type"] != "raw", entry["download_mib"] or float("inf")


def table():
    config = ROOT / "log_datasets/datasets.yml"
    entries = yaml.safe_load(config.read_text(encoding="utf-8"))["datasets"]
    descriptions = (ROOT / "DATASETS.md").read_text(encoding="utf-8")
    anchors = {}
    for line in descriptions.splitlines():
        if line.startswith("## "):
            heading = line[3:]
            for name in heading.split(", "):
                anchors[name] = heading.replace(", ", "-")

    yield "| Dataset | Labels | Data type | Download | Unpacked | Lines |"
    yield "|---|---|---|---|---|---|"
    for entry in sorted(entries, key=sort_key):
        name = entry["name"]
        link = f"[{name}]({DESCRIPTIONS_URL}#{anchors[name]})"
        download = size(entry["download_mib"])
        unpacked = size(entry["unpacked_mib"])
        requirements = entry.get("requires", [])
        if "git" in requirements:
            download += " clone"
        if "manual_download" in requirements:
            download += ", by hand"
        if "manual_extraction" in requirements:
            unpacked += ", by hand"
        if not entry["download"]:
            download += " (opt-in)"
        fields = [link, str(entry["labels"]).lower(), entry["type"].split("-")[0],
                  download, unpacked, entry["line_summary"]]
        yield "| " + " | ".join(fields) + " |"


if __name__ == "__main__":
    path = ROOT / "README.md"
    text = path.read_text(encoding="utf-8")
    start = text.index("| Dataset | Labels |")
    end = text.index("\n\n", start)
    path.write_text(text[:start] + "\n".join(table()) + text[end:], encoding="utf-8")
