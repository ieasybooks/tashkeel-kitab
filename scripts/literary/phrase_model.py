"""Pack contextual mark predictions without including the original passages."""
import hashlib
from pathlib import Path

DEFAULT = Path(__file__).with_name("ahlulbayt.bin")
HEADER = b"KitabPhraseV1\0"


def fingerprint(phrase):
    return hashlib.sha256(phrase.encode("utf8")).digest()[:16]


def save(path, entries):
    records = {}
    for phrase, marks in entries.items():
        key = fingerprint(phrase)
        if key in records:
            raise ValueError("Duplicate phrase fingerprint")
        records[key] = bytes(marks)
    with path.open("wb") as stream:
        stream.write(HEADER)
        for key, marks in sorted(records.items()):
            stream.write(key + len(marks).to_bytes(2, "big") + marks)


class PhraseModel:
    def __init__(self, path=DEFAULT):
        self.entries = {}
        with path.open("rb") as stream:
            if stream.read(len(HEADER)) != HEADER:
                raise ValueError("Unknown phrase model")
            while record := stream.read(18):
                size = int.from_bytes(record[16:], "big")
                marks = stream.read(size)
                if not size or len(marks) != size or max(marks) > 14:
                    raise ValueError("Invalid phrase record")
                self.entries[record[:16]] = marks

    def get(self, phrase):
        return self.entries.get(fingerprint(phrase))
