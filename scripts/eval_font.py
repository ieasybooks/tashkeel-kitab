#!/usr/bin/env python3
"""End-to-end HarfBuzz evaluation of compiled TashkeelKitab.ttf on Tashkeela val.txt / test.txt.

Shapes raw UNDIACRITIZED text through real HarfBuzz (uharfbuzz), extracts the exact
harakat mark glyphs emitted by the OpenType font for every character, and computes
the official Fadel et al. DER / WER / Accuracy tables (with & without case ending,
including & excluding no-diacritic characters) + shaping speed benchmarks!
"""
import argparse
import re
import time
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont

ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىيءآأؤإئة"
assert len(ARABIC_LETTERS) == 36 and len(set(ARABIC_LETTERS)) == 36
ARABIC_SET = set(ARABIC_LETTERS)
DIACRITICS = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652"}
SHADDA = "\u0651"
WORD_RE = re.compile(f"([{ARABIC_LETTERS}][\u064b-\u0652]*)+")

# Map EVERY Kitab mark glyph (including precomposed shadda/hamza combos and lowered variants)
# back to the exact Unicode harakat it represents!
GLYPH_TO_DIAC = {
    "uni064B": "\u064b",
    "uni064C": "\u064c",
    "uni064C.sixNine": "\u064c",
    "uni064D": "\u064d",
    "uni064D.lowered": "\u064d",
    "uni064E": "\u064e",
    "uni064F": "\u064f",
    "uni064F.filled": "\u064f",
    "uni064F.short": "\u064f",
    "uni0650": "\u0650",
    "uni0650.lowered": "\u0650",
    "uni0651": "\u0651",
    "uni0651064B": "\u0651\u064b",
    "uni0651064C": "\u0651\u064c",
    "uni0651064C.sixNine": "\u0651\u064c",
    "uni0651064D": "\u0651\u064d",
    "uni0651064E": "\u0651\u064e",
    "uni0651064F": "\u0651\u064f",
    "uni0651064F.filled": "\u0651\u064f",
    "uni0651064F.short": "\u0651\u064f",
    "uni06510650": "\u0651\u0650",
    "uni0652": "\u0652",
    "uni0652.downOpen": "\u0652",
    "uni0652.leftOpen": "\u0652",
    "uni0654064E": "\u064e",
    "uni0654064F": "\u064f",
    "uni0654064F.filled": "\u064f",
    "uni0654064F.short": "\u064f",
}


def normalize_diac(d: str) -> str:
    if not d:
        return ""
    has_shadda = SHADDA in d
    others = [ch for ch in d if ch != SHADDA and ch in DIACRITICS]
    vowel = others[-1] if others else ""
    if has_shadda:
        return SHADDA + vowel if vowel != "\u0652" else SHADDA
    return vowel


def parse_line(line: str):
    """Return (plain_text_space_sep, [(undiac_word, gold_diacs_tuple), ...]) matching Fadel style."""
    words = []
    for m in WORD_RE.finditer(line):
        w = m.group(0)
        letters, diacs = [], []
        i, n = 0, len(w)
        while i < n:
            ch = w[i]
            if ch in ARABIC_SET:
                j = i + 1
                while j < n and w[j] in DIACRITICS:
                    j += 1
                letters.append(ch)
                diacs.append(normalize_diac(w[i + 1 : j]))
                i = j
            else:
                i += 1
        if letters:
            words.append(("".join(letters), tuple(diacs)))
    plain = " ".join(u for u, _ in words)
    return plain, words


def shape_to_diacritized(hb_font, glyph_order, plain: str, features=None):
    """Shape raw undiacritized text with HarfBuzz and reconstruct Unicode diacritized string."""
    buf = hb.Buffer()
    buf.add_str(plain)
    buf.guess_segment_properties()
    # Disable Kitab's rlig ALLAH 3-char ligature only? NO! Keep ALL default features ON so we measure
    # the EXACT real-world font! Instead, handle any multi-char ligature cluster (like uni064406440647) properly!
    hb.shape(hb_font, buf, features or {})

    # Map Python str index -> UTF-8? Wait: uharfbuzz add_str sets cluster = Python codepoint index!
    # Verify: in uharfbuzz, add_str() sets cluster = codepoint index (0..len(plain)-1).
    # Note: RTL output is in visual order (reversed), so collect marks per cluster index.
    # For a single-letter cluster, all marks at that cluster belong to that letter.
    # For Kitab's uni064406440647 (الله: 3 letters ل+ل+ه merged into cluster of first ل):
    # Kitab keeps the marks in visual order around the ligature, with shadda+fatha on 2nd lam and vowel on heh.
    cluster_marks = {}
    lig_clusters = set()
    # Traverse in logical order (reverse of visual RTL order)
    infos = list(buf.glyph_infos)
    # Direction RTL -> reverse to get logical order
    if buf.direction == "rtl":
        infos = list(reversed(infos))

    for info in infos:
        gname = glyph_order[info.codepoint]
        cl = info.cluster
        if gname == "uni064406440647":
            lig_clusters.add(cl)
        d = GLYPH_TO_DIAC.get(gname)
        if d:
            cluster_marks.setdefault(cl, []).append(d)

    out_chars = []
    n = len(plain)
    i = 0
    while i < n:
        ch = plain[i]
        if ch in DIACRITICS:
            i += 1
            continue
        if i in lig_clusters and i + 2 < n and plain[i : i + 3] == "لله":
            # Kitab ligated لله into 1 glyph with cluster = i; marks in logical order belong to
            # [lam1, lam2, heh] (specifically shadda+fatha on lam2, case vowel on heh).
            ms = cluster_marks.get(i, [])
            m_lam1, m_lam2, m_heh = "", "", ""
            for m in ms:
                if SHADDA in m and not m_lam2:
                    m_lam2 = m
                elif not m_lam2 and m == "\u0650" and i > 0 and plain[i - 1] != "ا":
                    m_lam1 = m
                else:
                    m_heh = m
            out_chars.append(plain[i] + m_lam1)
            out_chars.append(plain[i + 1] + m_lam2)
            out_chars.append(plain[i + 2] + m_heh)
            i += 3
            continue

        out_chars.append(ch)
        if ch in ARABIC_SET:
            ms = cluster_marks.get(i)
            if ms:
                out_chars.append(normalize_diac("".join(ms)))
        i += 1
    return "".join(out_chars)


def evaluate(font_path: Path, data_path: Path, features=None, label: str = ""):
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))

    lines = [parse_line(line) for line in data_path.read_text(encoding="utf-8").splitlines()]
    lines = [(p, w) for p, w in lines if w]

    # Counters for (incl_nodiac, with_case)
    c_tot = {(a, b): 0 for a in (True, False) for b in (True, False)}
    c_err = {(a, b): 0 for a in (True, False) for b in (True, False)}
    w_tot = {(a, b): 0 for a in (True, False) for b in (True, False)}
    w_err = {(a, b): 0 for a in (True, False) for b in (True, False)}

    total_chars = 0
    total_words = 0
    t0 = time.perf_counter()

    for plain, gold_words in lines:
        total_chars += len(plain)
        total_words += len(gold_words)
        pred_text = shape_to_diacritized(hb_font, glyph_order, plain, features=features)
        _, pred_words = parse_line(pred_text)
        assert len(pred_words) == len(gold_words), f"Word count mismatch: {len(pred_words)} vs {len(gold_words)}"

        for (gu, gd), (pu, pd) in zip(gold_words, pred_words):
            assert gu == pu, f"Word mismatch: {gu} vs {pu}"
            L = len(gu)
            for incl_nodiac in (True, False):
                for with_case in (True, False):
                    limit = L if with_case else max(0, L - 1)
                    if limit == 0:
                        continue
                    key = (incl_nodiac, with_case)
                    w_has = w_bad = False
                    for idx in range(limit):
                        g, p = gd[idx], pd[idx]
                        if not incl_nodiac and g == "":
                            continue
                        w_has = True
                        c_tot[key] += 1
                        if g != p:
                            c_err[key] += 1
                            w_bad = True
                    if w_has:
                        w_tot[key] += 1
                        if w_bad:
                            w_err[key] += 1

    elapsed = time.perf_counter() - t0
    print(f"\n=== End-to-End HarfBuzz Evaluation: {label or data_path.name} ({len(lines):,} sents, {total_words:,} words) ===")
    print(f"Shaping speed: {elapsed:.2f}s total | {elapsed * 1000 / len(lines):.2f} ms/sent | {total_words / elapsed:,.0f} words/s | {total_chars / elapsed:,.0f} chars/s")

    def pct(e, t):
        return 100.0 * e / max(1, t)

    print("+---------------------------------------------------------------------------------------------+")
    print("|        |  With case ending  | Without case ending |  With case ending  | Without case ending |")
    print("| Metric |------------------------------------------+------------------------------------------|")
    print("|        |          Including no diacritic          |          Excluding no diacritic          |")
    print("|--------+------------------------------------------+------------------------------------------|")
    der_vals = [
        pct(c_err[(True, True)], c_tot[(True, True)]),
        pct(c_err[(True, False)], c_tot[(True, False)]),
        pct(c_err[(False, True)], c_tot[(False, True)]),
        pct(c_err[(False, False)], c_tot[(False, False)]),
    ]
    acc_vals = [100.0 - x for x in der_vals]
    wer_vals = [
        pct(w_err[(True, True)], w_tot[(True, True)]),
        pct(w_err[(True, False)], w_tot[(True, False)]),
        pct(w_err[(False, True)], w_tot[(False, True)]),
        pct(w_err[(False, False)], w_tot[(False, False)]),
    ]
    wacc_vals = [100.0 - x for x in wer_vals]
    print("| Acc %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(acc_vals))
    print("| DER %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(der_vals))
    print("| WER %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(wer_vals))
    print("| WAcc %% |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(wacc_vals))
    print("+---------------------------------------------------------------------------------------------+")

    return {
        "sentences": len(lines),
        "words": total_words,
        "chars": total_chars,
        "elapsed_s": round(elapsed, 3),
        "ms_per_sent": round(elapsed * 1000 / len(lines), 3),
        "words_per_sec": round(total_words / elapsed, 1),
        "accuracy_incl_nodiac_full": round(acc_vals[0], 2),
        "accuracy_incl_nodiac_nocase": round(acc_vals[1], 2),
        "accuracy_excl_nodiac_full": round(acc_vals[2], 2),
        "accuracy_excl_nodiac_nocase": round(acc_vals[3], 2),
        "der_incl_nodiac_full": round(der_vals[0], 2),
        "der_incl_nodiac_nocase": round(der_vals[1], 2),
        "der_excl_nodiac_full": round(der_vals[2], 2),
        "der_excl_nodiac_nocase": round(der_vals[3], 2),
        "wer_incl_nodiac_full": round(wer_vals[0], 2),
        "wer_incl_nodiac_nocase": round(wer_vals[1], 2),
        "wer_excl_nodiac_full": round(wer_vals[2], 2),
        "wer_excl_nodiac_nocase": round(wer_vals[3], 2),
    }


def demo_examples(font_path: Path):
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))

    samples = [
        "كتب الطالب الدرس في المدرسة",
        "العلم نور والجهل ظلام",
        "الحمد لله رب العالمين",
        "ذهب محمد إلى المسجد صباحا ثم عاد إلى البيت",
        "إن اللغة العربية من أجمل اللغات في العالم",
        "لم يكتب الطالب الواجب ولكنه قرأ الكتاب",
        "يمكن لهذا الخط أن يشكل النص العربي أثناء الكتابة دون أي برمجة",
        "بِسم الله الرحمن الرحيم",  # Partial manual diacritic on ب!
    ]
    print("\n=== Live HarfBuzz Shaping Examples ===")
    for s in samples:
        full = shape_to_diacritized(hb_font, glyph_order, s)
        nocase = shape_to_diacritized(hb_font, glyph_order, s, features={"ss01": True})
        raw = shape_to_diacritized(hb_font, glyph_order, s, features={"ss02": True})
        print(f"  IN:     {s}")
        print(f"  FULL:   {full}")
        print(f"  SS01:   {nocase}")
        if s == samples[0]:
            print(f"  SS02:   {raw}")
        print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", type=Path, default=Path("dist/TashkeelKitab.ttf"))
    ap.add_argument("--val", type=Path, default=Path("data/val.txt"))
    ap.add_argument("--test", type=Path, default=Path("data/test.txt"))
    ap.add_argument("--skip-test", action="store_true")
    args = ap.parse_args()

    demo_examples(args.font)
    evaluate(args.font, args.val, label="Tashkeela val.txt (Default Full)")
    evaluate(args.font, args.val, features={"ss01": True}, label="Tashkeela val.txt (ss01 NoCase)")
    if not args.skip_test:
        evaluate(args.font, args.test, label="Tashkeela test.txt (Default Full)")
        evaluate(args.font, args.test, features={"ss01": True}, label="Tashkeela test.txt (ss01 NoCase)")


if __name__ == "__main__":
    main()
