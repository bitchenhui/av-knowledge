"""Bind public daily corpus outputs to an Actions artifact for asynchronous archiving."""
import hashlib
import json
from pathlib import Path
import sys
from datetime import date


def receipt(root, day, artifact):
    if date.fromisoformat(day).isoformat() != day or not artifact.isdigit() or int(artifact) <= 0:
        raise ValueError("bad artifact identity")
    files = {}
    for kind in ("docs", "sft"):
        path = f"corpus/{kind}_v1_{day}.jsonl"
        data = (root/path).read_bytes()
        if not data or len(data) > 45000000:
            raise ValueError("unexpected corpus size")
        files[path] = [len(data), hashlib.sha256(data).hexdigest()]
    out = root/"docs/reports/assets"/(day+".json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(dict(artifact=artifact, files=files), sort_keys=True)+"\n")


if __name__ == "__main__":
    receipt(Path.cwd(), *sys.argv[1:])
