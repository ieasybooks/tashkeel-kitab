#!/usr/bin/env python3
"""End-to-end HarfBuzz evaluation of compiled TashkeelKitab.ttf across MSA, Tashkeela, and all 6,236 Quran ayat.

Shapes raw UNDIACRITIZED text through real HarfBuzz (uharfbuzz), extracts the exact
harakat + dagger-alif mark glyphs emitted by the OpenType font for every character,
and computes DER / WER / Accuracy tables + full 6,236-ayah Quran exactness & Ayat al-Dayn timing.
"""
import argparse
import json
import re
import time
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont

ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىيءآأؤإئة"
assert len(ARABIC_LETTERS) == 36 and len(set(ARABIC_LETTERS)) == 36
ARABIC_SET = set(ARABIC_LETTERS)
DIACRITICS = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652", "\u0670"}
SHADDA = "\u0651"
DAGGER = "\u0670"
WORD_RE = re.compile(f"([{ARABIC_LETTERS}][\u064b-\u0652\u0670]*)+")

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
    "uni0670": "\u0670",
    "uni0670.large": "\u0670",
    "uni0670.isol": "\u0670",
    "uni0670.lellah": "\u0670",
    "uni06510670": "\u0651\u0670",
}


def normalize_diac(d: str) -> str:
    if not d:
        return ""
    has_shadda = SHADDA in d
    has_dagger = DAGGER in d
    others = [ch for ch in d if ch not in (SHADDA, DAGGER) and ch in DIACRITICS]
    vowel = others[-1] if others else ""
    if has_shadda and vowel == "\u0652":
        vowel = ""
    if has_dagger:
        if has_shadda:
            return "\u0651\u064e\u0670"
        if vowel == "\u064e":
            return "\u064e\u0670"
        return "\u0670"
    if has_shadda:
        return SHADDA + vowel
    return vowel


def parse_segment(seg: str):
    words = []
    for m in WORD_RE.finditer(seg):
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


def load_eval_segments(path: Path):
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        for seg in line.split(" | "):
            p, ws = parse_segment(seg)
            if ws:
                items.append((p, ws))
    return items


def shape_to_diacritized(hb_font, glyph_order, plain: str, features=None):
    buf = hb.Buffer()
    buf.add_str(plain)
    buf.guess_segment_properties()
    hb.shape(hb_font, buf, features or {})

    cluster_marks = {}
    lig_clusters = set()
    infos = list(buf.glyph_infos)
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
            ms = cluster_marks.get(i, [])
            m_lam1, m_lam2, m_heh = "", "", ""
            for m in ms:
                if SHADDA in m and not m_lam2:
                    m_lam2 = m
                elif m == DAGGER and m_lam2 and not m_heh:
                    m_lam2 = normalize_diac(m_lam2 + m)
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


def evaluate(font_path: Path, data_path: Path, features=None, label: str = "", ignore_dagger: bool = False):
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))
    lines = load_eval_segments(data_path)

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
        _, pred_words = parse_segment(pred_text)
        assert len(pred_words) == len(gold_words), f"Word count mismatch: {len(pred_words)} vs {len(gold_words)} in {plain[:60]}"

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
                        if ignore_dagger:
                            g = g.replace(DAGGER, "")
                            p = p.replace(DAGGER, "")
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
    print(f"\n=== End-to-End HarfBuzz Evaluation: {label or data_path.name} ({len(lines):,} segs, {total_words:,} words) ===")
    print(f"Shaping speed: {elapsed:.2f}s total | {elapsed * 1000 / len(lines):.2f} ms/seg | {total_words / elapsed:,.0f} words/s")

    def pct(e, t):
        return 100.0 * e / max(1, t)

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
    print("+---------------------------------------------------------------------------------------------+")
    print("|        |  With case ending  | Without case ending |  With case ending  | Without case ending |")
    print("| Metric |------------------------------------------+------------------------------------------|")
    print("|        |          Including no diacritic          |          Excluding no diacritic          |")
    print("|--------+------------------------------------------+------------------------------------------|")
    print("| Acc %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(acc_vals))
    print("| DER %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(der_vals))
    print("| WER %%  |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(wer_vals))
    print("| WAcc %% |        %5.2f%%      |        %5.2f%%       |        %5.2f%%      |        %5.2f%%       |" % tuple(wacc_vals))
    print("+---------------------------------------------------------------------------------------------+")

    return {
        "segments": len(lines),
        "words": total_words,
        "chars": total_chars,
        "elapsed_s": round(elapsed, 3),
        "ms_per_seg": round(elapsed * 1000 / len(lines), 3),
        "words_per_sec": round(total_words / elapsed, 1),
        "accuracy_incl_nodiac_full": round(acc_vals[0], 2),
        "accuracy_incl_nodiac_nocase": round(acc_vals[1], 2),
        "accuracy_excl_nodiac_full": round(acc_vals[2], 2),
        "accuracy_excl_nodiac_nocase": round(acc_vals[3], 2),
        "der_incl_nodiac_full": round(der_vals[0], 2),
        "der_incl_nodiac_nocase": round(der_vals[1], 2),
        "wer_incl_nodiac_full": round(wer_vals[0], 2),
        "wer_incl_nodiac_nocase": round(wer_vals[1], 2),
    }


def evaluate_quran(font_path: Path, quran_tsv: Path):
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))

    rows = [l.rstrip("\n").split("\t") for l in quran_tsv.read_text(encoding="utf-8").splitlines() if l.strip()]
    tot_v = ok_v = tot_w = ok_w = tot_c = ok_c = 0
    bad_verses = []
    dayn_ms = 0.0
    t0 = time.perf_counter()

    for s, a, gold_txt in rows:
        plain, gold_words = parse_segment(gold_txt)
        vt0 = time.perf_counter()
        pred_txt = shape_to_diacritized(hb_font, glyph_order, plain)
        vt_ms = (time.perf_counter() - vt0) * 1000
        if s == "2" and a == "282":
            dayn_ms = vt_ms
        _, pred_words = parse_segment(pred_txt)
        tot_v += 1
        v_ok = True
        diffs = []
        for (gu, gd), (pu, pd) in zip(gold_words, pred_words):
            tot_w += 1
            if gd == pd:
                ok_w += 1
            else:
                v_ok = False
                g_str = "".join(c + d for c, d in zip(gu, gd))
                p_str = "".join(c + d for c, d in zip(pu, pd))
                diffs.append((g_str, p_str))
            for g, p in zip(gd, pd):
                tot_c += 1
                if g == p:
                    ok_c += 1
        if v_ok:
            ok_v += 1
        else:
            bad_verses.append((f"{s}:{a}", diffs[:4]))

    elapsed = time.perf_counter() - t0
    print(f"\n=== End-to-End HarfBuzz Evaluation: ALL {tot_v:,} QURAN AYAT ===")
    print(f"Full-ayah 100% exact : {ok_v:,}/{tot_v:,} ({100.0 * ok_v / tot_v:.4f}%)")
    print(f"Word accuracy        : {ok_w:,}/{tot_w:,} ({100.0 * ok_w / tot_w:.4f}%)")
    print(f"Character accuracy   : {ok_c:,}/{tot_c:,} ({100.0 * ok_c / tot_c:.4f}%)")
    print(f"Shaping speed        : {elapsed:.2f}s total ({elapsed * 1000 / tot_v:.2f} ms/ayah, {tot_w / elapsed:,.0f} words/s) | Ayat al-Dayn (2:282): {dayn_ms:.2f} ms")
    if bad_verses:
        print(f"First {min(15, len(bad_verses))} mismatched ayat:")
        for ref, ds in bad_verses[:15]:
            print(f"  {ref}: {ds}")

    # Also test Quran embedded inside MSA prose (no start/end assumptions!)
    prose_tests = [
        ("قال الله تعالى: قل هو الله أحد", "قُلْ هُوَ اللَّهُ أَحَدٌ"),
        ("وقرأ في صلاته بسم الله الرحمن الرحيم الحمد لله رب العالمين", "بِسْمِ اللَّهِ الرَّحْمَٰنِ الرَّحِيمِ الْحَمْدُ لِلَّهِ رَبِّ الْعَالَمِينَ"),
        ("آية الكرسي تبدأ بقوله الله لا إله إلا هو الحي القيوم", "اللَّهُ لَا إِلَٰهَ إِلَّا هُوَ الْحَيُّ الْقَيُّومُ"),
    ]
    print("\n=== Embedded Quran-in-MSA Prose Check ===")
    for inp, expected_sub in prose_tests:
        out = shape_to_diacritized(hb_font, glyph_order, inp)
        hit = expected_sub in out
        print(f"  [{'PASS' if hit else 'FAIL'}] {out}")

    return {
        "verses_total": tot_v,
        "verses_exact": ok_v,
        "verse_exact_pct": round(100.0 * ok_v / tot_v, 4),
        "words_total": tot_w,
        "words_exact": ok_w,
        "word_acc_pct": round(100.0 * ok_w / tot_w, 4),
        "chars_total": tot_c,
        "chars_exact": ok_c,
        "char_acc_pct": round(100.0 * ok_c / tot_c, 4),
        "elapsed_s": round(elapsed, 3),
        "ms_per_ayah": round(elapsed * 1000 / tot_v, 3),
        "ayat_al_dayn_ms": round(dayn_ms, 2),
        "mismatched_count": len(bad_verses),
    }


def evaluate_quran_fragments(font_path: Path, quran_tsv: Path, span: int = 3):
    """Shape every `span`-word excerpt of a longer ayah on its own (no surrounding words) and count exact ones."""
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))

    rows = [l.rstrip("\n").split("\t") for l in quran_tsv.read_text(encoding="utf-8").splitlines() if l.strip()]
    tot = ok = tot_w = ok_w = 0
    t0 = time.perf_counter()
    for _, _, gold_txt in rows:
        _, gold_words = parse_segment(gold_txt)
        if len(gold_words) <= span:
            continue
        for st in range(len(gold_words) - span + 1):
            part = gold_words[st : st + span]
            pred_txt = shape_to_diacritized(hb_font, glyph_order, " ".join(u for u, _ in part))
            _, pred_words = parse_segment(pred_txt)
            hits = sum(1 for (gu, gd), (pu, pd) in zip(part, pred_words) if gd == pd)
            tot += 1
            ok += hits == span and len(pred_words) == span
            tot_w += span
            ok_w += hits
    elapsed = time.perf_counter() - t0
    print(f"\n=== Quran excerpts: every {span}-word span of a longer ayah, shaped on its own ===")
    print(f"Exact excerpts : {ok:,}/{tot:,} ({100.0 * ok / tot:.2f}%)")
    print(f"Word accuracy  : {ok_w:,}/{tot_w:,} ({100.0 * ok_w / tot_w:.2f}%)  [{elapsed:.1f}s]")
    return {
        "span_words": span,
        "excerpts_total": tot,
        "excerpts_exact": ok,
        "excerpt_exact_pct": round(100.0 * ok / tot, 2),
        "words_total": tot_w,
        "words_exact": ok_w,
        "word_acc_pct": round(100.0 * ok_w / tot_w, 2),
    }


def demo_examples(font_path: Path):
    tt = TTFont(font_path)
    glyph_order = tt.getGlyphOrder()
    hb_font = hb.Font(hb.Face(hb.Blob(font_path.read_bytes())))

    samples = [
        "كتب الطالب الدرس في المدرسة",
        "يكتب بالقلم",
        "أن يكتب بالقلم",
        "لم يكتب بالقلم",
        "في المكتبة الوطنية الحديثة",
        "إن اللغة العربية من أجمل اللغات في العالم",
        "يمكن لهذا الخط أن يشكل النص العربي أثناء الكتابة دون أي برمجة",
        "بِسم الله الرحمن الرحيم",
        "قل هو الله أحد",
        "الله لا إله إلا هو الحي القيوم لا تأخذه سنة ولا نوم",
        "إنا أعطيناك الكوثر",
        "والعصر إن الإنسان لفي خسر",
    ]
    print("\n=== Live HarfBuzz Shaping Examples ===")
    for s in samples:
        full = shape_to_diacritized(hb_font, glyph_order, s)
        nocase = shape_to_diacritized(hb_font, glyph_order, s, features={"ss01": True})
        print(f"  IN:   {s}")
        print(f"  FULL: {full}")
        if s in (samples[0], samples[6], samples[8]):
            print(f"  SS01: {nocase}")
        print()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", type=Path, default=Path("dist/TashkeelKitab.ttf"))
    ap.add_argument("--msa-val", type=Path, default=Path("data/msa5m_val.txt"))
    ap.add_argument("--msa-test", type=Path, default=Path("data/msa5m_test.txt"))
    ap.add_argument("--shard4-test", type=Path, default=Path("data/msa_test.txt"))
    ap.add_argument("--tash-test", type=Path, default=Path("../tashkeel-font/data/test.txt"))
    ap.add_argument("--quran", type=Path, default=Path("data/quran_imlaei_6236.tsv"))
    ap.add_argument("--skip-val", action="store_true")
    ap.add_argument("--out-json", type=Path, default=None)
    args = ap.parse_args()

    demo_examples(args.font)
    res = {}
    if args.quran.exists():
        res["quran_6236"] = evaluate_quran(args.font, args.quran)
        res["quran_excerpts_3w"] = evaluate_quran_fragments(args.font, args.quran, span=3)
    if not args.skip_val and args.msa_val.exists():
        res["msa5m_val_full"] = evaluate(args.font, args.msa_val, label="5M MSA Held-Out val (Default Full)")
    if args.msa_test.exists():
        res["msa5m_test_full"] = evaluate(args.font, args.msa_test, label="5M MSA Held-Out test (Default Full)")
        res["msa5m_test_ss01"] = evaluate(args.font, args.msa_test, features={"ss01": True}, label="5M MSA Held-Out test (ss01 NoCase)")
    if args.shard4_test.exists():
        res["shard4_test_full"] = evaluate(args.font, args.shard4_test, label="Shard-4 Held-Out test (Apples-to-Apples)")
    if args.tash_test.exists():
        res["tashkeela_test_full"] = evaluate(args.font, args.tash_test, label="Tashkeela test.txt (8-mark compare)", ignore_dagger=True)
    if args.out_json:
        args.out_json.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nSaved benchmark JSON to {args.out_json}")


if __name__ == "__main__":
    main()
