"""Optional offline preprocessor for Kitab. Requires numpy and onnxruntime."""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

from phrase_model import PhraseModel
import numpy as np
import onnxruntime as ort

HERE = Path(__file__).resolve().parent
VOCAB = json.loads((HERE / "shakkelha.json").read_text(encoding="utf8"))
IDS = VOCAB["characters"]
MARKS = [VOCAB["classes"][str(i)] for i in range(15)]
LETTERS = VOCAB["arabic_letters"]
WORD = re.compile(f"(?:[{LETTERS}][\u064b-\u0652\u0670]*)+")
SHA = "41ed03075e80847aaef2bfdb65f123b7f225ff6a179a507b1ec3e6152184fa71"


def load_model(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("Expected the verified Shakkelha sigmoid model")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def predict(model, plain):
    ids = [1] + [IDS.get(c, 3) for c in plain] + [2]
    scores = model.run(None, {"input_ids": np.array([ids], dtype=np.int64)})[0]
    return scores[0, 1:-1, :15]


def tokenize(text):
    for match in WORD.finditer(text):
        pairs = re.findall(f"([{LETTERS}])([\u064b-\u0652\u0670]*)", match.group())
        yield match, "".join(c for c, _ in pairs), [d for _, d in pairs]


def contexts(words, i):
    for radius in (2, 1):
        if radius <= i < len(words) - radius:
            yield " ".join(words[i-radius:i+radius+1])


def decode(words, scores, lexicon):
    offset = 0
    for i, word in enumerate(words):
        rows = scores[offset:offset+len(word)]
        offset += len(word) + 1
        ids = rows.argmax(axis=1)
        for key in contexts(words, i):
            labels = lexicon.get(key)
            if labels is not None and len(labels) == len(word):
                # Avoid replacing a confident neural prediction with an edition variant.
                for j, label in enumerate(labels):
                    if rows[j, label] >= 0.08 and rows[j, ids[j]] < 0.85:
                        ids[j] = label
                break
        yield tuple(MARKS[j] for j in ids)


def render(model, lexicon, text):
    matches = list(tokenize(text))
    result = []
    end = 0
    start = 0
    while start < len(matches):
        stop = start + 1
        while stop < len(matches) and matches[stop][0].end() - matches[start][0].start() <= 2400:
            stop += 1
        group = matches[start:stop]
        words = [w for _, w, _ in group]
        predictions = decode(words, predict(model, " ".join(words)), lexicon)
        for (match, word, typed), marks in zip(group, predictions):
            result.append(text[end:match.start()])
            result.extend(c + (d or p) for c, d, p in zip(word, typed, marks))
            end = match.end()
        start = stop
    return "".join(result) + text[end:]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("model", type=Path)
    parser.add_argument("--lexicon", type=Path)
    args = parser.parse_args()
    model = load_model(args.model)
    lexicon = PhraseModel(args.lexicon) if args.lexicon else {}
    for line in sys.stdin:
        sys.stdout.write(render(model, lexicon, line))
