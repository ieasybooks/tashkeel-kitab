"""Compare Shakkelha and the adapted model on identical stripped input."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

import numpy as np

from phrase_model import PhraseModel
from diacritize import decode, predict, load_model

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eval_font import load_eval_segments, parse_segment


def benchmark(segments, lexicon, model=None, cached=None, literary=False):
    totals = defaultdict(Counter)
    offset = 0
    for name, (plain, gold) in segments:
        if not plain:
            continue
        if len(plain) > 2400:
            raise ValueError("Segment too long")
        scores = predict(model, plain) if cached is None else cached[offset:offset+len(plain)]
        offset += len(plain)
        words = plain.split()
        counts = totals[name]
        for (word, marks), base, adapted in zip(gold, decode(words, scores, {}),
                                                decode(words, scores, lexicon), strict=True):
            marks = tuple(m.replace("ٰ", "") for m in marks)
            if literary and (not any(marks) or any(not m and c not in "اويىآ" for c, m in zip(word, marks))):
                continue
            counts["words"] += 1
            counts["base_correct"] += base == marks
            counts["adapted_correct"] += adapted == marks
            counts["changed"] += base != adapted
            counts["letters"] += len(word)
            counts["correct_letters"] += sum(x == y for x, y in zip(marks, adapted))
    if cached is not None:
        assert offset == len(cached)
    for counts in totals.values():
        for key in ("base", "adapted"):
            counts[key + "_accuracy"] = round(100 * counts[key + "_correct"] / counts["words"], 4)
    return totals


def book_segments(data):
    for name, text in data:
        _, pairs = parse_segment(text)
        group = []
        length = 0
        for word, marks in pairs:
            if length + len(word) > 2400:
                yield name, (" ".join(w for w, _ in group), group)
                group = []
                length = 0
            group.append((word, marks))
            length += len(word) + 1
        if group:
            yield name, (" ".join(w for w, _ in group), group)


if __name__ == "__main__":
    model_path, lex_path, test_path = map(Path, sys.argv[1:4])
    lexicon = PhraseModel(lex_path)
    literary = test_path.suffix == ".json"
    if literary:
        data = json.loads(test_path.read_text(encoding="utf8"))
        segments = book_segments(data)
    else:
        segments = ((test_path.stem, s) for s in load_eval_segments(test_path))
    model = load_model(model_path)
    print(json.dumps(benchmark(segments, lexicon, model, literary=literary), indent=2))
