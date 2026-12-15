"""Fetch a single verified public asset outside the checkout. No upload permissions."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CACHE = Path(os.environ.get("AVK_CACHE", Path.home()/".cache/av-knowledge"))
BASE = "887bf3ca290e8fc290f8e958d8989edb3be49e0c"
PATH = re.compile(r"paper/[0-9]{4}\.[0-9]{4,5}(?:v[0-9]+)?\.pdf|corpus/(?:docs|sft)_v1_[0-9]{4}-[0-9]{2}-[0-9]{2}\.jsonl")


def checked(data, spec):
    if [len(data), hashlib.sha256(data).hexdigest()] != spec:
        raise ValueError("asset size or digest mismatch")
    return data


def spec_for(name):
    if not PATH.fullmatch(name):
        raise ValueError("not a public asset")
    day = Path(name).stem[-10:]
    receipt = ROOT/"docs/reports/assets"/(day+".json")
    if name.startswith("corpus/") and receipt.is_file():
        return json.loads(receipt.read_bytes())["files"][name], False
    return json.loads((ROOT/"config/public-assets.json").read_bytes())["files"][name], True


def member(raw, name, spec):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        if name not in z.namelist() and name.startswith("corpus/"):
            name = Path(name).name
        if z.namelist().count(name) != 1 or z.getinfo(name).file_size != spec[0]:
            raise ValueError("wrong or duplicate member")
        return checked(z.read(name), spec)


def fetch(name, archive=None, drive=None):
    spec, legacy = spec_for(name)
    path = CACHE/name
    if path.is_file():
        checked(path.read_bytes(), spec)
        return path
    if archive:
        data = member(Path(archive).read_bytes(), name, spec)
    elif drive:
        index = json.loads(Path(drive).read_bytes())
        bundle = index["paths"][name]
        fid, size, digest = index["bundles"][bundle]
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,150}", fid) or not 0 < size <= 120000000:
            raise ValueError("invalid bundle")
        local = Path(drive).parent/"backup"/bundle
        if local.name != bundle or not bundle.endswith(".zip"):
            raise ValueError("invalid archive name")
        if local.is_file():
            raw = local.read_bytes()
        else:
            request = urllib.request.Request(
                "https://www.googleapis.com/drive/v3/files/"+fid+"?alt=media")
            request.add_unredirected_header("Authorization", "Bearer "+os.environ["AVK_DRIVE_ACCESS_TOKEN"])
            with urllib.request.urlopen(request, timeout=120) as f:
                raw = f.read(size+1)
        data = member(checked(raw, [size, digest]), name, spec)
    elif legacy:
        url = "https://raw.githubusercontent.com/bitchenhui/av-knowledge/"+BASE+"/"+name
        with urllib.request.urlopen(url, timeout=90) as f:
            data = checked(f.read(spec[0]+1), spec)
    else:
        raise ValueError("provide --drive-index or --archive from the daily run")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)
    return path


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--archive")
    group.add_argument("--drive-index", default=os.getenv("AVK_DRIVE_INDEX"))
    args = p.parse_args()
    print(fetch(args.name, args.archive, args.drive_index))
