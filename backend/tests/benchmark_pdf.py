"""Measure the academic parser in a fresh process, excluding fixture generation."""

from collections import Counter
import json
from pathlib import Path
import resource
import sys
import time

from backend.app.parser.pdf_pipeline import parse_pdf


def measure(pdf_path: Path, assets_dir: Path) -> dict:
    start = time.monotonic()
    block_counts = Counter()
    page_count = 0
    for page in parse_pdf(pdf_path, assets_dir):
        page_count += 1
        block_counts.update(block["block_type"] for block in page["blocks"])
    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return {
        "pages": page_count,
        "blocks": dict(block_counts),
        "peak_rss_bytes": peak_rss if sys.platform == "darwin" else peak_rss * 1024,
        "seconds": round(time.monotonic() - start, 3),
    }


if __name__ == "__main__":
    print(json.dumps(measure(Path(sys.argv[1]), Path(sys.argv[2]))))
