"""Fit a conservative phrase lexicon from local Arabic editions."""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import sys

from phrase_model import save
from diacritize import MARKS, contexts, tokenize


def passages(root):
    def read(name):
        return json.loads((root / (name + ".json")).read_text(encoding="utf8"))

    for name in ("khutab", "kutub", "hikam"):
        for item in read(name):
            yield name, item["text"]
    for name, start, stop in (("sahifa", 4, None), ("maf", 19, -1)):
        for chapter in read(name)["chapters"][start:stop]:
            for block in chapter["blocks"]:
                if block["type"] == "p":
                    yield name, block.get("text", "")
    poems = (root / "poems.ts").read_text(encoding="utf8")
    for poem in json.loads(poems.split("export const poems: Poem[] = ")[1].strip().rstrip(";")):
        for verse in poem["verses"]:
            yield "muallaqat", " ".join(verse)
    for path in sorted((root / "diya").glob("*.dart")):
        for prayer in re.findall(r"arabicText:\s*'''(.*?)'''", path.read_text(encoding="utf8"), re.S):
            yield "diya", prayer


def label(mark):
    return MARKS.index("ّ" * ("ّ" in mark) + mark.replace("ّ", ""))


def fit(records, heldout=None):
    votes = defaultdict(Counter)
    totals = Counter()
    seen = set()
    for name, passage in records:
        text = passage.translate(str.maketrans("یکٱ", "يكا", "ـ"))
        for line in re.split(r"[.!؟؛\n]", text):
            tokens = list(tokenize(line))
            words = [w for _, w, _ in tokens]
            key = " ".join(words)
            if len(words) < 3 or key in seen:
                continue
            seen.add(key)
            if int(hashlib.sha256(key.encode()).hexdigest(), 16) % 10 == 0:
                if heldout is not None:
                    heldout.append((name, line))
                continue
            for i, (_, word, marks) in enumerate(tokens):
                # Reject unmarked prose and sparsely marked headwords.
                if not any(marks) or any(not m and c not in "اويىآ" for c, m in zip(word, marks)):
                    continue
                try:
                    labels = tuple(map(label, marks))
                except ValueError:
                    continue
                if not 0 < i < len(words)-1:
                    continue
                totals[name] += 1
                for context in contexts(words, i):
                    votes[context][labels] += 1
    print(dict(totals))
    return {k: next(iter(v)) for k, v in votes.items() if len(v) == 1}


if __name__ == "__main__":
    heldout = []
    lexicon = fit(passages(Path(sys.argv[1])), heldout)
    if len(sys.argv) > 3:
        Path(sys.argv[3]).write_text(json.dumps(heldout, ensure_ascii=False), encoding="utf8")
    print(len(lexicon), "consistent contexts")
    save(Path(sys.argv[2]), lexicon)
