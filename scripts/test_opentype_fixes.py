#!/usr/bin/env python3
"""Fast standalone HarfBuzz regression suite for scripts/build_font.py OpenType fixes.

Compiles a tiny self-contained test font directly against `base/Kitab-Regular.woff2` in ~1-2 seconds
(zero external datasets required!) and verifies:
  1. `ss01` 0% punctuation/digit/quote/ornate-paren leaks (`،`, `؛`, `؟`, `.`, `!`, `:`, `«»`, `﴿﴾`, digits)
  2. `ss02` hides 100% of harakat & dagger alif while preserving hamza (`أ`/`إ`) & madda (`آ`)
  3. `ٱ` (U+0671 Alif Wasla), `ـ` (U+0640 Tatweel), `ی`/`ک` (U+06CC/U+06A9) transparent handling & joining
  4. Quranic waqf-mark space collapsing (`ۖۗۘۙۚۛۜ۞۩`), incl. consecutive double waqf (36:52 `ۜ ۗ`)
  5. Partial-vocalization guard: standalone shadda (`أسّسْتُ`, `إنّ`, `محمّد`, `علّم`, `حبّس`),
     reversed & duplicate marks (`كَتََّبَ`, `الرََّحْمَنِ`), carrier tanwin (`فِعْلاً`, `حِلاًّ`, `ومَحطّاً`, `وندىً`),
     keyboard `لاَ`/`لاّ` (`هلاّ`, `إلاّ`, `اللاّتي`, `ولاّجُ`), and 0% pre-vocalized overwrites
  6. Pass 2S `predict_syntax_last` <-> HarfBuzz GSUB exact parity (mabni/pronoun protection, pre-الـ sandhi,
     diptotes, geminate/nisba final-shadda preservation, sound fem plural accusative, broken plurals)
  7. Two-tone COLR v0 on hamza+vowel ligatures (`uni0654064E/F/.short`) + upstream 5 CPAL palettes `0..4`
  8. Optional `--max-len-tag 12` compilation check (11-letter word)

Usage:
  python3 scripts/test_opentype_fixes.py
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import uharfbuzz as hb
from fontTools.ttLib import TTFont

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_font as bf
import eval_font as ef

MINI_LEXICON: dict[str, tuple[str, ...]] = {
    "كتب": ("\u064e", "\u064e", "\u064e"),
    "الطالب": ("", "", "\u0651\u064e", "", "\u0650", "\u064f"),
    "الدرس": ("", "", "\u0651\u064e", "\u0652", "\u064e"),
    "ثم": ("\u064f", "\u0651\u064e"),
    "ذهب": ("\u064e", "\u064e", "\u064e"),
    "فهل": ("\u064e", "\u064e", "\u0652"),
    "فهم": ("\u064e", "\u0650", "\u064e"),
    "نعم": ("\u064e", "\u064e", "\u0652"),
    "كتاب": ("\u0650", "\u064e", "", "\u064c"),
    "الحمد": ("", "\u0652", "\u064e", "\u0652", "\u064f"),
    "لله": ("\u0650", "\u0651\u064e\u0670", "\u0650"),
    "الله": ("", "", "\u0651\u064e\u0670", "\u064f"),
    "بسم": ("\u0650", "\u0652", "\u0650"),
    "الرحمن": ("", "", "\u0651\u064e", "\u0652", "\u064e\u0670", "\u0650"),
    "الرحيم": ("", "", "\u0651\u064e", "\u0650", "", "\u0650"),
    "ابن": ("", "\u0652", "\u064f"),
    "اسم": ("", "\u0652", "\u064f"),
    "فارسي": ("\u064e", "", "\u0650", "\u0650", "\u0651\u064c"),
    "يقول": ("\u064e", "\u064f", "", "\u064f"),
    "أسست": ("\u064e", "\u0651\u064e", "\u0652", "\u064f"),
    "الشمس": ("", "", "\u0651\u064e", "\u0652", "\u0650"),
    "محمد": ("\u064f", "\u064e", "\u0651\u064e", "\u064c"),
    "إن": ("\u0650", "\u0651\u064e"),
    "رب": ("\u064e", "\u0651\u0650"),
    "علم": ("\u064e", "\u064e", "\u064e"),          # no shadda -> tests user-shadda prepend on علّم
    "حبس": ("\u064e", "\u0652", "\u064e"),          # sukun -> tests illegal sukun drop on حبّس
    "سمو": ("\u064f", "", "\u064c"),                # empty -> tests bare user-shadda preservation on سمّو
    "أكل": ("\u064e", "\u064e", "\u064e"),
    "إبراهيم": ("\u0650", "\u0652", "\u064e", "", "\u0650", "", "\u064f"),
    "آمنا": ("", "\u0650", "\u064b", ""),
    "لا": ("\u064e", ""),
    "إلا": ("\u0650", "\u0651\u064e", ""),
    "رجلا": ("\u064e", "\u064f", "\u064b", ""),
    "فعلا": ("\u0650", "\u0652", "\u064b", ""),
    "حلا": ("\u0650", "\u0651\u064b", ""),
    "هلا": ("\u064e", "\u0651\u064e", ""),
    "اللاتي": ("", "", "\u0651\u064e", "", "\u0650", ""),
    "ولاج": ("\u064e", "\u0651", "", "\u064f"),
    "ومحطا": ("\u064e", "\u064e", "\u064e", "\u0651\u064b", ""),
    "وندى": ("\u064e", "\u064e", "\u064b", ""),
    "الملأ": ("", "\u0652", "\u064e", "\u064e", "\u064f"),
    "المبدئ": ("", "\u0652", "\u064f", "\u0652", "\u0650", "\u064f"),
    # Pass 2S test vocabulary
    "في": ("\u0650", ""),
    "إلى": ("\u0650", "\u064e", ""),
    "من": ("\u0650", "\u0652"),
    "عن": ("\u064e", "\u0652"),
    "أو": ("\u064e", "\u0652"),
    "لم": ("\u064e", "\u0652"),
    "لن": ("\u064e", "\u0652"),
    "ذلك": ("\u064e", "\u0650", "\u064e"),
    "حيث": ("\u064e", "\u0652", "\u064f"),
    "غيرهم": ("\u064e", "\u0652", "\u0650", "\u0650", "\u0652"),
    "اليوم": ("", "\u0652", "\u064e", "\u0652", "\u064f"),
    "الأصل": ("", "\u0652", "\u064e", "\u0652", "\u064f"),
    "الناس": ("", "", "\u0651\u064e", "", "\u064f"),
    "عثمان": ("\u064f", "\u0652", "\u064e", "", "\u064f"),
    "العام": ("", "\u0652", "\u064e", "", "\u064f"),          # year: no final shadda
    "الجار": ("", "", "\u0651\u064e", "", "\u064f"),              # neighbour: no final shadda
    "مكة": ("\u064e", "\u0651\u064e", "\u064f"),
    "الحق": ("", "\u0652", "\u064e", "\u0651\u064f"),
    "النبي": ("", "", "\u0651\u064e", "\u0650", "\u0651\u064f"),
    "بالحق": ("\u0650", "", "\u0652", "\u064e", "\u0651\u064f"),
    "اللغات": ("", "", "\u0651\u064f", "\u064e", "", "\u064f"),
    "الأوقات": ("", "\u0652", "\u064e", "\u0652", "\u064e", "", "\u064f"),
    "يكتب": ("\u064e", "\u0652", "\u064f", "\u064f"),
    "بالقلم": ("\u0650", "", "\u0652", "\u064e", "\u064e", "\u064f"),
    "مرقدنا": ("\u064e", "\u0652", "\u064e", "\u0650", "\u064e", ""),
    "هذا": ("\u064e", "\u064e", ""),
    "فأسقيناكموه": ("\u064e", "\u064e", "\u0652", "\u064e", "\u0652", "\u064e", "", "\u064f", "\u064f", "", "\u064f"),
}

MINI_PREV_BIGRAMS = [
    ("بسم", "الله", ("", "", "\u0651\u064e\u0670", "\u0650")),
]

MINI_QURAN = {
    "q_long": [],
    "q_3w": [
        ((("من", "مرقدنا"), "هذا", ()), ("\u064e\u0670", "\u064e", "")),
        ((("بسم", "الله"), "الرحمن", ()), ("", "", "\u0651\u064e", "\u0652", "\u064e\u0670", "\u0650")),
    ],
    "q_2w": [],
    "q_1w": {},
}


def build_mini_model() -> dict:
    lvl1 = {}
    for ch in bf.ARABIC_LETTERS:
        for tag in (ch, "^" + ch, ch + "$", "^" + ch + "$"):
            lvl1[(tag,)] = "\u064e"
    return {
        "char_tables": {"1": lvl1, "2L": {}, "2R": {}, "3L": {}, "3R": {}, "3C": {}, "4L": {}, "4R": {}, "5C": {}},
        "pruned_lex": {w: (d, [(i, d[i]) for i in range(len(w))]) for w, d in MINI_LEXICON.items()},
        "prev_bigrams": list(MINI_PREV_BIGRAMS),
        "next_bigrams": [],
        "quran": MINI_QURAN,
    }


def shape_glyphs(hbf, gorder: list[str], text: str, features: dict | None = None) -> list[str]:
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hbf, buf, features or {})
    infos = list(reversed(buf.glyph_infos)) if buf.direction == "rtl" else list(buf.glyph_infos)
    return [gorder[i.codepoint] for i in infos]


def run_suite(ttf_path: Path) -> None:
    tt = TTFont(ttf_path)
    gorder = tt.getGlyphOrder()
    hbf = hb.Font(hb.Face(hb.Blob(ttf_path.read_bytes())))

    # 1. ss01 zero punctuation/digit/quote/paren leaks
    punct_cases = [
        "الدرس،", "ذهب؛", "فهم؟", "كتاب.", "نعم!", "الطالب:",
        "«كتاب»", "﴿الحمد﴾", "كتاب١٢٣", "كتاب۱۲۳", "كتاب123", "(الدرس)", "الطالب",
    ]
    for s in punct_cases:
        gs = shape_glyphs(hbf, gorder, s, {"ss01": True})
        assert "tashkeel.blank" in gs, f"ss01 failed to strip final vowel before delimiter in {s!r}: {gs}"

    gs_la = shape_glyphs(hbf, gorder, "لا إلا الله،", {"ss01": True})
    assert "uni064E" in gs_la and "uni0651064E" in gs_la and "uni064F" not in gs_la, f"ss01 Lam-Alif/comma failed: {gs_la}"
    gs_mala = shape_glyphs(hbf, gorder, "الملأ،", {"ss01": True})
    assert "uni0654" in gs_mala and "uni0654064F" not in gs_mala, f"ss01 hamza+damma strip failed: {gs_mala}"
    print("[PASS] 1. ss01 0% leaks across 13 punctuation/digit/quote/paren/EOS cases + Lam-Alif/الملأ")

    # 2. ss02 hide-all + hamza preservation
    gs_ss02 = shape_glyphs(hbf, gorder, "أكل إبراهيم آمنا بسم الله الرحمن الرحيم", {"ss02": True})
    leaked = [g for g in gs_ss02 if g in ef.GLYPH_TO_DIAC]
    assert not leaked, f"ss02 leaked harakat: {leaked}"
    assert "uni0654" in gs_ss02 and "uni0655" in gs_ss02, f"ss02 dropped hamzas: {gs_ss02}"
    print("[PASS] 2. ss02 hides 100% harakat/dagger alif while preserving hamza & madda")

    # 3. Alif Wasla (ٱ), Tatweel (ـ), Persian ی/ک
    gs_w1 = shape_glyphs(hbf, gorder, "ٱللَّهِ")
    assert any(g.startswith("uni0671") for g in gs_w1) and gs_w1.count("uni0650") == 1, f"ٱللَّهِ corrupted: {gs_w1}"
    gs_ibn = shape_glyphs(hbf, gorder, "ٱبن")
    assert gs_ibn[0].startswith("uni0671") and gs_ibn[1].startswith("uni0628"), f"vowel collided on ٱ: {gs_ibn}"

    gs_tat_voc = shape_glyphs(hbf, gorder, "الرَّحْمَـٰنِ")
    assert any(g.startswith("uni0640") for g in gs_tat_voc) and gs_tat_voc.count("uni0670") == 1, f"الرَّحْمَـٰنِ broken: {gs_tat_voc}"
    gs_tat_plain = shape_glyphs(hbf, gorder, "الرحمـن")
    assert any(g.startswith("uni0640") for g in gs_tat_plain) and "uni0670" in gs_tat_plain, f"الرحمـن split: {gs_tat_plain}"
    assert "uni0645.medi" in gs_tat_plain and "uni0646.fina" in gs_tat_plain, f"tatweel broke cursive joining: {gs_tat_plain}"
    gs_tat_bi = shape_glyphs(hbf, gorder, "بـسـم اللـه")
    assert gs_tat_bi[-1] == "uni0650", f"bigram failed across tatweel: {gs_tat_bi}"
    gs_hijri = shape_glyphs(hbf, gorder, "500 هـ")
    assert not any(g in ef.GLYPH_TO_DIAC for g in gs_hijri), f"Hijri هـ got spurious vowel: {gs_hijri}"

    gs_fa = shape_glyphs(hbf, gorder, "کتاب فارسی یقول")
    assert any(g.startswith("uni06A9") for g in gs_fa) and any(g.startswith("uni06CC") for g in gs_fa), f"ی/ک lost: {gs_fa}"
    assert "uni0651064C" in gs_fa, f"فارسی failed alias match: {gs_fa}"
    print("[PASS] 3. ٱ (U+0671), ـ (U+0640 + joining + Hijri هـ), ی/ک (U+06CC/U+06A9)")

    # 4. Quranic waqf-mark space collapsing (single & consecutive double waqf 36:52!)
    gs_wq1 = shape_glyphs(hbf, gorder, "بسم ۖ الله ۚ الرحمن")
    assert gs_wq1.count("space") == 4 and "uni06D6" in gs_wq1 and "uni06DA" in gs_wq1 and "uni0670" in gs_wq1, f"single waqf failed: {gs_wq1}"
    gs_wq2 = shape_glyphs(hbf, gorder, "من مرقدنا ۜ ۗ هذا")
    assert gs_wq2.count("space") == 4 and "uni06DC" in gs_wq2 and "uni06D7" in gs_wq2 and "uni0670" in gs_wq2, f"36:52 double-waqf failed: {gs_wq2}"
    gs_wq3 = shape_glyphs(hbf, gorder, "۞ بسم ۛ الله ۩")
    assert "uni06DE" in gs_wq3 and "uni06DB" in gs_wq3 and "uni06E9" in gs_wq3 and "uni0650" in gs_wq3[-3:], f"۞/۩ waqf failed: {gs_wq3}"
    print("[PASS] 4. Quranic waqf-mark space collapsing (ۖ/ۚ/ۛ/۞/۩ + 36:52 double-waqf ۜ ۗ)")

    # 5. Partial-vocalization guard: standalone shadda, reversed/dup marks, Xاً, لاّ, pre-voc pass-through
    gs_ass = shape_glyphs(hbf, gorder, "أسّسْتُ")
    assert "uni0654064E" in gs_ass and "uni0651064E" in gs_ass and "uni0651" not in gs_ass, f"أسّسْتُ failed: {gs_ass}"
    gs_inna = shape_glyphs(hbf, gorder, "إنّ")
    assert "uni0650" in gs_inna and "uni0651064E" in gs_inna and "uni0651" not in gs_inna, f"إنّ failed: {gs_inna}"
    gs_all = shape_glyphs(hbf, gorder, "علّم")
    assert "uni0651064E" in gs_all and "uni0651" not in gs_all, f"علّم shadda prepend failed: {gs_all}"
    gs_hab = shape_glyphs(hbf, gorder, "حبّس")
    assert "uni0652" not in gs_hab and "uni0651" in gs_hab, f"حبّس sukun+shadda drop failed: {gs_hab}"
    gs_sam = shape_glyphs(hbf, gorder, "سمّو")
    assert "uni0651" in gs_sam and "tashkeel.user_shadda" not in gs_sam, f"سمّو bare shadda lost: {gs_sam}"
    assert shape_glyphs(hbf, gorder, "الر\u064e\u064e\u0651حْمَنِ") == shape_glyphs(hbf, gorder, "الر\u0651\u064eحْمَنِ")
    assert shape_glyphs(hbf, gorder, "فِعْلاً").count("uni064B") == 1
    assert "uni0651064B" in shape_glyphs(hbf, gorder, "حِلاًّ") and "uni064E" not in shape_glyphs(hbf, gorder, "حِلاًّ")
    assert shape_glyphs(hbf, gorder, "ومَحطّاً").count("uni064B") == 1
    assert shape_glyphs(hbf, gorder, "وندىً").count("uni064B") == 1
    assert shape_glyphs(hbf, gorder, "لاَ").count("uni064E") == 1
    for w_la in ("هلاّ", "إلاّ", "اللاّتي"):
        gsw = shape_glyphs(hbf, gorder, w_la)
        assert "uni0651064E" in gsw and "uni0651" not in gsw, f"keyboard لاّ failed on {w_la}: {gsw}"
    gs_wal = shape_glyphs(hbf, gorder, "ولاّجُ")
    assert gs_wal.count("uni0651") + gs_wal.count("uni0651064E") == 1, f"ولاّجُ duplicate shadda: {gs_wal}"
    gs_prevoc = shape_glyphs(hbf, gorder, "كُتُبٌ")
    assert gs_prevoc.count("uni064F") == 2 and gs_prevoc.count("uni064C") == 1 and "uni064E" not in gs_prevoc
    print("[PASS] 5. Partial-vocalization guard (standalone shadda, reversed/dup marks, Xاً, لاّ, 0% overwrites)")

    # 6. Pass 2S exact parity: predict_syntax_last <-> HarfBuzz GSUB
    syn_sentences = [
        ("في ذلك اليوم", {"ذلك": "\u064e", "اليوم": "\u064f"}),           # mabni ذلك protected!
        ("من حيث الأصل", {"حيث": "\u064f", "الأصل": "\u064f"}),          # mabni حيث protected!
        ("من غيرهم الناس", {"غيرهم": "\u0652", "الناس": "\u064f"}),      # pronoun -هم protected!
        ("من الناس", {"من": "\u064e", "الناس": "\u0650"}),               # pre-الـ sandhi مِنَ!
        ("عن النبي", {"عن": "\u0650", "النبي": "\u0651\u0650"}),         # pre-الـ sandhi عَنِ + nisba النَّبِيِّ!
        ("في الحق", {"الحق": "\u0651\u0650"}),                           # geminate final-shadda الْحَقِّ!
        ("إن الحق", {"الحق": "\u0651\u064e"}),                           # geminate acc الْحَقَّ!
        ("بالحق", {"بالحق": "\u0651\u0650"}),                            # attached prep geminate بِالْحَقِّ!
        ("في مكة", {"مكة": "\u064e"}),                                   # diptote مَكَّةَ!
        ("عن عثمان", {"عثمان": "\u064e"}),                               # diptote عُثْمَانَ!
        ("في العام", {"العام": "\u0650"}),                               # الْعَامِ (year), not الْعَامِّ
        ("إلى الجار", {"الجار": "\u0650"}),                              # الْجَارِ (neighbour), not الْجَارِّ
        ("إن اللغات", {"اللغات": "\u0650"}),                             # sound fem plural acc اللُّغَاتِ!
        ("إن الأوقات", {"الأوقات": "\u064e"}),                           # broken plural acc الْأَوْقَاتَ!
        ("لن يكتب", {"يكتب": "\u064e"}),                                 # subjunctive يَكْتُبَ!
        ("لم يكتب الدرس", {"لم": "\u0652", "يكتب": "\u0650"}),           # jussive before الـ يَكْتُبِ!
        ("لم يكتب بالقلم", {"يكتب": "\u0652", "بالقلم": "\u0650"}),      # jussive يَكْتُبْ + بِالْقَلَمِ!
    ]
    for sent, checks in syn_sentences:
        out = ef.shape_to_diacritized(hbf, gorder, sent)
        _, words = ef.parse_segment(out)
        uv = [u for u, _ in words]
        for idx, (u, pred_d) in enumerate(words):
            pu = uv[idx - 1] if idx > 0 else None
            nu = uv[idx + 1] if idx + 1 < len(uv) else None
            expected_last = bf.predict_syntax_last(pu, u, nu)
            if expected_last is None:
                expected_last = MINI_LEXICON[u][-1]
            assert pred_d[-1] == expected_last, (
                f"Pass 2S Python/GSUB mismatch on {sent!r} word {u!r}: HB={pred_d[-1]!r} vs py={expected_last!r} ({out})"
            )
            if u in checks:
                assert pred_d[-1] == checks[u], f"Pass 2S assertion failed on {sent!r} {u!r}: got {pred_d[-1]!r}, want {checks[u]!r} ({out})"
    print(f"[PASS] 6. Pass 2S exact Python<->HarfBuzz parity across all {len(syn_sentences)} syntactic test cases")

    # 7. Two-tone COLR v0 + upstream 5 CPAL palettes preserved bit-for-bit!
    cpal = tt["CPAL"]
    colr = tt["COLR"]
    assert len(cpal.palettes) == 5, f"Expected upstream 5 CPAL palettes, got {len(cpal.palettes)}"
    p0 = cpal.palettes[0][0]
    assert (p0.red, p0.green, p0.blue) == (0x25, 0x63, 0xEB), f"Palette 0 changed from upstream blue: {p0}"
    for hg in ("uni0654064E", "uni0654064F", "uni0654064F.short"):
        if hg in tt["glyf"]:
            recs = colr.ColorLayers.get(hg, [])
            assert len(recs) == 2 and recs[0].colorID == 0xFFFF and recs[1].colorID == 0, f"Bad 2-tone COLR for {hg}: {recs}"
    assert "uni0654" not in colr.ColorLayers, "Pure hamza uni0654 should remain foreground ink"
    tt.close()
    print("[PASS] 7. Two-tone COLR v0 (hamza=0xFFFF, vowel=0) + upstream 5 CPAL palettes preserved")


def main():
    base_font = REPO_ROOT / "base" / "Kitab-Regular.woff2"
    assert base_font.exists(), f"Missing base font at {base_font}"
    model = build_mini_model()
    tmp_dir = Path(tempfile.mkdtemp(prefix="tashkeel_ot_test_"))
    try:
        # Test 1: Default Regular + max_len_tag=9 (default CLI settings)
        reg_ttf = tmp_dir / "Test-Regular.ttf"
        reg_w2 = tmp_dir / "Test-Regular.woff2"
        bf.compile_font(base_font, model, reg_ttf, reg_w2)
        assert reg_w2.exists() and reg_w2.stat().st_size > 10_000
        run_suite(reg_ttf)

        # Test 2: Optional --max-len-tag 12 (11-letter word)
        long_ttf = tmp_dir / "Test-Long.ttf"
        bf.compile_font(base_font, model, long_ttf, None, max_len_tag=12)
        tl = TTFont(long_ttf)
        gorder = tl.getGlyphOrder()
        hbf = hb.Font(hb.Face(hb.Blob(long_ttf.read_bytes())))
        out_long = ef.shape_to_diacritized(hbf, gorder, "فأسقيناكموه")
        assert out_long == "فَأَسْقَيْنَاكُمُوهُ", f"11-letter word failed with max_len_tag=12: {out_long}"
        tl.close()
        print("[PASS] 8. --max-len-tag 12 compiles and vocalizes an 11-letter word")
        print("\nALL OPENTYPE REGRESSION TESTS PASSED!")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
