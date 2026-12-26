"""Download pinned source editions into a local directory for train.py."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from urllib.request import urlopen
import hashlib
from time import sleep

NAHJ = "WWGTX/NahjulBalaghah/79c4ba0e363150eec5d87092fe0a44e472486f16"
SAHIFA = "OpenShiaLib/al-sahifa-al-sajjadiya/1eb4019ff9c9b062a338abdb6b302e4960e36467"
MAF = "OpenShiaLib/mafatih-al-jinan/73459fa9dc36148a04ab601996cc816779583ac0"
POEMS = "k3at/muallaqat/59ec8bd6b4c469c3f6550de89ef103ef2b64ea8e"
DIYA = "alyassin900/diyaa/0b6e11394130cb9898c5dcac97d5389b326fbcf4"


def files():
    for key in ("khutab", "kutub", "hikam"):
        yield f"{NAHJ}/nahj_{key}.json", key + ".json"
    yield SAHIFA + "/content/ar/book.json", "sahifa.json"
    yield MAF + "/content/ar/book.json", "maf.json"
    yield POEMS + "/src/data/poems.ts", "poems.ts"
    for path in Path(__file__).with_name("prayers.txt").read_text().splitlines():
        yield DIYA + "/" + path, "diya/" + Path(path).name


def fetch(pair):
    path, name = pair
    for attempt in range(3):
        try:
            with urlopen("https://raw.githubusercontent.com/" + path, timeout=90) as response:
                raw = response.read()
            if hashlib.sha256(raw).hexdigest() != digests[name]:
                raise ValueError(f"Source checksum mismatch for {name}")
            (root / name).write_bytes(raw)
            return
        except OSError:
            if attempt == 2:
                raise
            sleep(2 ** attempt)


if __name__ == "__main__":
    manifest = Path(__file__).with_name("sources.sha256").read_text()
    digests = {name: digest for digest, name in (row.split() for row in manifest.splitlines())}
    root = Path(sys.argv[1])
    (root / "diya").mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(fetch, files()))
