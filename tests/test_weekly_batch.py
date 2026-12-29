import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from weekly_batch import publish_document, shard


class WeeklyBatch(unittest.TestCase):
    def test_complete_partition(self):
        spec = yaml.safe_load((ROOT / ".github/workflows/weekly-synthesis.yml").read_text())
        strategy = spec["jobs"]["synthesize"]["strategy"]
        self.assertFalse(strategy["fail-fast"])
        self.assertEqual(strategy["max-parallel"], 1)
        for label, n, parts in (("domains", 8, 2), ("entities", 30, 6)):
            batches = [b for b in strategy["matrix"]["batch"] if b.startswith(label)]
            ids = [item for b in batches for item in shard(range(n), b.split("-")[1]+f"/{parts}")]
            self.assertCountEqual(ids, range(n))
        for bad in ("-1/6", "0/0", "2/2"):
            with self.assertRaises(ValueError):
                shard([], bad)

    def test_deadline_preserves_last_good_document(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory)/"item.md"
            publish_document(dest, "old")
            with patch.object(Path, "replace", side_effect=TimeoutError), self.assertRaises(TimeoutError):
                publish_document(dest, "interrupted")
            self.assertEqual(dest.read_text(), "old")
            self.assertEqual(list(Path(directory).glob("*.md")), [dest])
            publish_document(dest, "new")
            self.assertEqual(dest.read_text(), "new")
