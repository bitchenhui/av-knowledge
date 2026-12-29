"""Serial weekly batches with atomic Markdown checkpoints."""
from pathlib import Path
from tempfile import NamedTemporaryFile


def shard(items, spec):
    index, count = map(int, spec.split("/"))
    if not 0 <= index < count:
        raise ValueError("invalid shard")
    return items[index::count]


def publish_document(path, text):
    # Use a hidden file outside the staged Markdown glob. A deadline must
    # never leave a partial document with an updated data cutoff.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".weekly-", delete=False) as output:
        output.write(text)
    Path(output.name).replace(path)
