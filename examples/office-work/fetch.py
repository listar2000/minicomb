# /// script
# requires-python = ">=3.12"
# dependencies = ["pypdf==7.4.2"]
# ///
"""Download the document of each item in `items/` and put it beside its `item.json`.

Run it once, before the pipeline: `uv run fetch.py`. `source` in `item.json` has the address and the hash of the
original, and in `pages` the first and the last page of each part that we take, if it is not all of them. A document
that is there already stays as it is.
"""

import hashlib
import io
import json
import sys
import urllib.request
from pathlib import Path

from pypdf import PdfReader, PdfWriter

for path in sorted(Path(__file__).parent.glob("items/*/item.json")):
    item = json.loads(path.read_text())
    seed = path.parent / item["seed"]
    if seed.exists():
        print(f"{seed.name} is there already")
        continue
    source = item["source"]
    request = urllib.request.Request(source["url"], headers={"User-Agent": "document-fetch/1.0"})
    with urllib.request.urlopen(request, timeout=300) as response:
        original = response.read()
    if (sha256 := hashlib.sha256(original).hexdigest()) != source["sha256"]:
        sys.exit(f"{source['url']} has another document today: its SHA-256 is {sha256} and not {source['sha256']}")
    if "pages" in source:
        pages = PdfReader(io.BytesIO(original)).pages
        cut = PdfWriter()
        for first, last in source["pages"]:
            for page in pages[first - 1 : last]:
                cut.add_page(page)
        cut.compress_identical_objects(remove_unreferenced=True)
        cut.write(seed)
    else:
        seed.write_bytes(original)
    print(f"{seed.name} is new")
