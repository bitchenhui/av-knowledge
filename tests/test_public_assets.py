import hashlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import public_assets as assets
from asset_receipt import receipt


class TestAssets(unittest.TestCase):
    def test_private_or_relative_path(self):
        for name in ("collections/a.pdf", "../paper/1234.12345.pdf", "corpus/private.jsonl", "paper/../secret"):
            with self.assertRaises(ValueError):
                assets.spec_for(name)

    def test_daily(self):
        with tempfile.TemporaryDirectory() as d, patch.object(assets, "ROOT", Path(d)), patch.object(assets, "CACHE", Path(d)/"cache"):
            folder = Path(d)/"corpus"
            folder.mkdir()
            archive = Path(d)/"input.zip"
            with zipfile.ZipFile(archive, "w") as z:
                for kind in ("sft", "docs"):
                    f = folder/(kind+"_v1_2026-12-15.jsonl")
                    f.write_bytes(b"test")
                    z.write(f, f.name)
            receipt(Path(d), "2026-12-15", "42")
            target = assets.fetch("corpus/"+f.name, archive)
            self.assertEqual(target.read_bytes(), b"test")
            target.write_bytes(b"edited")
            with self.assertRaises(ValueError):
                assets.fetch("corpus/"+f.name, archive)

    def test_wrong_file(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("paper/1234.12345.pdf", b"bad")
        with self.assertRaises(ValueError):
            assets.member(out.getvalue(), "paper/1234.12345.pdf", [3, hashlib.sha256(b"abc").hexdigest()])
