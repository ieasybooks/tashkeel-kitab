#!/usr/bin/env python3
"""Train and compile TashkeelKitab: a pure-OpenType live Arabic diacritization font.

Pipeline compiled into GSUB (prepended to ccmp, before Kitab's hamza/joining/rlig):
  Pass 0: Tag word starts with exact length (@L1..@L9) & word ends (@E) [IgnoreMarks]
  Pass 1: Protect any letter already followed by a user-typed diacritic (@D_*) [flags=0]
  Pass 2: Exact contextual word bigrams (prev_word + space + word, word + space + next_word) [IgnoreMarks]
  Pass 3: Pruned high-frequency word lexicon (only letters differing from CharNG!) [IgnoreMarks]
  Pass 4: Pruned character n-gram backoff cascade (5C -> 4L -> 4R -> 3C -> 3L -> 3R -> 2L -> 2R -> 1) [IgnoreMarks]
  Pass 5: Cleanup: revert all temporary @D_* / @L* / @E glyphs back to Kitab nominal glyphs [flags=0]
  ... followed by Kitab's untouched ccmp -> init/medi/fina -> rlig -> calt -> GPOS mark/mkmk/curs/kern!

Additional OpenType user controls (appended after rlig/calt):
  - ss01: Internal vowels only (hides word-final case endings while keeping shadda)
  - ss02: Raw mode (hides all harakat)
  - COLR/CPAL: Palette 0 = Foreground ink, Palette 1 = Subtle Royal Blue harakat,
               Palette 2 = Warm Amber harakat, Palette 3 = Emerald harakat
"""
import argparse
import json
import pickle
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from fontTools.colorLib.builder import buildCOLR, buildCPAL
from fontTools.otlLib.builder import buildCoverage, buildLookup
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables._g_l_y_f import Glyph

ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىيءآأؤإئة"
assert len(ARABIC_LETTERS) == 36 and len(set(ARABIC_LETTERS)) == 36
ARABIC_SET = set(ARABIC_LETTERS)
LETTER_TO_IDX = {ch: i for i, ch in enumerate(ARABIC_LETTERS)}
DIACRITICS = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652"}
SHADDA = "\u0651"
WORD_RE = re.compile(f"([{ARABIC_LETTERS}][\u064b-\u0652]*)+")

# 15 canonical diacritic classes
DIAC_CLASSES = [
    "",
    "\u064b",  # fathatan
    "\u064c",  # dammatan
    "\u064d",  # kasratan
    "\u064e",  # fatha
    "\u064f",  # damma
    "\u0650",  # kasra
    "\u0651",  # shadda
    "\u0652",  # sukun
    "\u0651\u064b",
    "\u0651\u064c",
    "\u0651\u064d",
    "\u0651\u064e",
    "\u0651\u064f",
    "\u0651\u0650",
]
DIAC_TO_MARK_GLYPHS = {
    "": [],
    "\u064b": ["uni064B"],
    "\u064c": ["uni064C"],
    "\u064d": ["uni064D"],
    "\u064e": ["uni064E"],
    "\u064f": ["uni064F"],
    "\u0650": ["uni0650"],
    "\u0651": ["uni0651"],
    "\u0652": ["uni0652"],
    "\u0651\u064b": ["uni0651", "uni064B"],
    "\u0651\u064c": ["uni0651", "uni064C"],
    "\u0651\u064d": ["uni0651", "uni064D"],
    "\u0651\u064e": ["uni0651", "uni064E"],
    "\u0651\u064f": ["uni0651", "uni064F"],
    "\u0651\u0650": ["uni0651", "uni0650"],
}
USER_MARK_GLYPHS = ["uni064B", "uni064C", "uni064D", "uni064E", "uni064F", "uni0650", "uni0651", "uni0652"]
IGNORE_MARKS = 0x0008


def normalize_diac(d: str) -> str:
    if not d:
        return ""
    has_shadda = SHADDA in d
    others = [ch for ch in d if ch != SHADDA and ch in DIACRITICS]
    vowel = others[-1] if others else ""
    if has_shadda:
        return SHADDA + vowel if vowel != "\u0652" else SHADDA
    return vowel


def parse_word(diac_word: str):
    letters, diacs = [], []
    i, n = 0, len(diac_word)
    while i < n:
        ch = diac_word[i]
        if ch in ARABIC_SET:
            j = i + 1
            while j < n and diac_word[j] in DIACRITICS:
                j += 1
            letters.append(ch)
            diacs.append(normalize_diac(diac_word[i + 1 : j]))
            i = j
        else:
            i += 1
    return "".join(letters), tuple(diacs)


def iter_sentences(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            words = []
            for m in WORD_RE.finditer(line):
                u, d = parse_word(m.group(0))
                if u:
                    words.append((u, d))
            if words:
                yield words


def tok_word(u: str):
    L = len(u)
    if L == 1:
        return ["^" + u[0] + "$"]
    return ["^" + u[0]] + list(u[1:-1]) + [u[-1] + "$"]


# ---------------------------------------------------------------------------
# 1. Model training (strictly on train.txt!)
# ---------------------------------------------------------------------------
def train_model(
    train_path: Path,
    lex_top_k: int = 45000,
    max_prev_bi: int = 10000,
    max_next_bi: int = 4000,
    char_min_gain: int = 6,
    max_word_len: int = 12,
):
    t0 = time.time()
    train_sents = list(iter_sentences(train_path))
    print(f"Loaded {len(train_sents):,} train sentences in {time.time() - t0:.1f}s")

    # --- A. Pruned Character N-gram cascade ---
    specs = [
        ("1",  lambda t, i: (t[i],)),
        ("2L", lambda t, i: (t[i - 1], t[i]) if i >= 1 else None),
        ("2R", lambda t, i: (t[i], t[i + 1]) if i + 1 < len(t) else None),
        ("3L", lambda t, i: (t[i - 2], t[i - 1], t[i]) if i >= 2 else None),
        ("3R", lambda t, i: (t[i], t[i + 1], t[i + 2]) if i + 2 < len(t) else None),
        ("3C", lambda t, i: (t[i - 1], t[i], t[i + 1]) if i >= 1 and i + 1 < len(t) else None),
        ("4L", lambda t, i: (t[i - 2], t[i - 1], t[i], t[i + 1]) if i >= 2 and i + 1 < len(t) else None),
        ("4R", lambda t, i: (t[i - 1], t[i], t[i + 1], t[i + 2]) if i >= 1 and i + 2 < len(t) else None),
        ("5C", lambda t, i: (t[i - 2], t[i - 1], t[i], t[i + 1], t[i + 2]) if i >= 2 and i + 2 < len(t) else None),
    ]
    target_pos_map = {"1": 0, "2L": 1, "2R": 0, "3L": 2, "3R": 0, "3C": 1, "4L": 2, "4R": 1, "5C": 2}
    ng_counts = {name: defaultdict(Counter) for name, _ in specs}

    word_counts = Counter()
    word_diac = defaultdict(Counter)
    bi_prev = defaultdict(Counter)
    bi_next = defaultdict(Counter)

    for sent in train_sents:
        for i, (u, d) in enumerate(sent):
            word_counts[u] += 1
            word_diac[u][d] += 1
            if i > 0:
                bi_prev[(sent[i - 1][0], u)][d] += 1
            if i + 1 < len(sent):
                bi_next[(u, sent[i + 1][0])][d] += 1
            t = tok_word(u)
            for pos, y in enumerate(d):
                for name, fn in specs:
                    k = fn(t, pos)
                    if k is not None:
                        ng_counts[name][k][y] += 1

    # Bottom-up hierarchical pruning
    char_tables = {}
    def predict_coarse(t, i, active):
        for name, fn in reversed(specs):
            if name not in active:
                continue
            k = fn(t, i)
            if k is not None and k in char_tables[name]:
                return char_tables[name][k]
        return ""

    # Level 1: cover ALL 4 * 36 = 144 boundary-tagged single letters
    char_tables["1"] = {}
    for ch in ARABIC_LETTERS:
        for tag in (ch, "^" + ch, ch + "$", "^" + ch + "$"):
            cnt = ng_counts["1"].get((tag,))
            if cnt:
                char_tables["1"][(tag,)] = cnt.most_common(1)[0][0]
            else:
                # Fallback to unigram letter
                c_all = ng_counts["1"].get((ch,))
                char_tables["1"][(tag,)] = c_all.most_common(1)[0][0] if c_all else ""

    active = {"1"}
    for name, fn in specs[1:]:
        tbl = {}
        tpos = target_pos_map[name]
        for key, cnt in ng_counts[name].items():
            tot = sum(cnt.values())
            if tot < char_min_gain:
                continue
            best_y, best_c = cnt.most_common(1)[0]
            coarse_y = predict_coarse(key, tpos, active)
            if best_y != coarse_y:
                if best_c - cnt.get(coarse_y, 0) >= char_min_gain:
                    tbl[key] = best_y
        char_tables[name] = tbl
        active.add(name)

    # Phonological safeguards for unseen OOV words (e.g. modern MSA words like برمجة / اللغات):
    # 1. Consonant immediately before word-final ة$ defaults to fatha (unless it's ا/آ or already shadda+fatha)
    for ch in ARABIC_LETTERS:
        if ch not in ("ا", "آ", "ى", "ة"):
            k = (ch, "ة$")
            if k not in char_tables["2R"]:
                char_tables["2R"][k] = "\u064e"
            elif char_tables["2R"][k] in ("\u0652", "\u0650", "\u064f"):
                char_tables["2R"][k] = "\u064e"
    # 2. Sun-letter assimilation after word-start ال: ل before sun letter takes "" (no sukun)
    for sun in "تثدذرزسشصضطظلن":
        k3 = ("^ا", "ل", sun)
        if k3 not in char_tables["3C"] or char_tables["3C"][k3] == "\u0652":
            char_tables["3C"][k3] = ""

    def predict_char(u: str):
        t = tok_word(u)
        return tuple(predict_coarse(t, i, active) for i in range(len(u)))

    # --- B. Redundancy-pruned high-frequency word lexicon ---
    best_uni = {w: cnt.most_common(1)[0][0] for w, cnt in word_diac.items()}
    ordered_words = [w for w, _ in word_counts.most_common() if 1 <= len(w) <= max_word_len]
    raw_lex = {w: best_uni[w] for w in ordered_words[:lex_top_k]}
    # Keep ONLY words where lexicon differs from CharNG! Store exact diff positions!
    pruned_lex = {}
    for w, d in raw_lex.items():
        cd = predict_char(w)
        if d != cd:
            diffs = [(i, d[i]) for i in range(len(w)) if d[i] != cd[i]]
            pruned_lex[w] = (d, diffs)

    # --- C. High-gain prev & next bigrams ---
    prev_ranked = []
    for (pw, w), cnt in bi_prev.items():
        if not (1 <= len(pw) <= 8 and 1 <= len(w) <= max_word_len):
            continue
        tot = sum(cnt.values())
        if tot < 4:
            continue
        top_d, top_c = cnt.most_common(1)[0]
        base_d = raw_lex.get(w) or predict_char(w)
        if top_d != base_d:
            diff_chars = sum(1 for a, b in zip(top_d, base_d) if a != b)
            margin = top_c - cnt.get(base_d, 0)
            if margin >= 3 and top_c / tot >= 0.55:
                prev_ranked.append((margin * diff_chars, margin, pw, w, top_d))
    prev_ranked.sort(reverse=True)
    prev_bigrams = [(pw, w, d) for _, _, pw, w, d in prev_ranked[:max_prev_bi]]

    next_ranked = []
    for (w, nw), cnt in bi_next.items():
        if not (1 <= len(w) <= max_word_len and 1 <= len(nw) <= 8):
            continue
        tot = sum(cnt.values())
        if tot < 4:
            continue
        top_d, top_c = cnt.most_common(1)[0]
        base_d = raw_lex.get(w) or predict_char(w)
        if top_d != base_d:
            diff_chars = sum(1 for a, b in zip(top_d, base_d) if a != b)
            margin = top_c - cnt.get(base_d, 0)
            if margin >= 3 and top_c / tot >= 0.55:
                next_ranked.append((margin * diff_chars, margin, w, nw, top_d))
    next_ranked.sort(reverse=True)
    next_bigrams = [(w, nw, d) for _, _, w, nw, d in next_ranked[:max_next_bi]]

    print(
        f"Trained model in {time.time() - t0:.1f}s: "
        f"prev_bi={len(prev_bigrams):,}, next_bi={len(next_bigrams):,}, "
        f"pruned_lex={len(pruned_lex):,} (from top-{lex_top_k:,}), "
        f"char_ng={sum(len(v) for v in char_tables.values()):,}"
    )
    return {
        "char_tables": char_tables,
        "pruned_lex": pruned_lex,
        "prev_bigrams": prev_bigrams,
        "next_bigrams": next_bigrams,
    }


# ---------------------------------------------------------------------------
# 2. OpenType GSUB binary builder helpers
# ---------------------------------------------------------------------------
def shift_gsub_lookups(gsub_table, offset: int):
    for fr in gsub_table.FeatureList.FeatureRecord:
        fr.Feature.LookupListIndex = [idx + offset for idx in fr.Feature.LookupListIndex]
    for lk in gsub_table.LookupList.Lookup:
        for st in lk.SubTable:
            inner = st.ExtSubTable if hasattr(st, "ExtSubTable") else st
            if getattr(inner, "SubstLookupRecord", None):
                for rec in inner.SubstLookupRecord:
                    rec.LookupListIndex += offset
            if getattr(inner, "SubRuleSet", None):
                for rs in inner.SubRuleSet:
                    if rs:
                        for r in rs.SubRule:
                            for rec in r.SubstLookupRecord:
                                rec.LookupListIndex += offset
            if getattr(inner, "SubClassSet", None):
                for cs in inner.SubClassSet:
                    if cs:
                        for r in cs.SubClassRule:
                            for rec in r.SubstLookupRecord:
                                rec.LookupListIndex += offset
            if getattr(inner, "ChainSubRuleSet", None):
                for rs in inner.ChainSubRuleSet:
                    if rs:
                        for r in rs.ChainSubRule:
                            for rec in r.SubstLookupRecord:
                                rec.LookupListIndex += offset
            if getattr(inner, "ChainSubClassSet", None):
                for cs in inner.ChainSubClassSet:
                    if cs:
                        for r in cs.ChainSubClassRule:
                            for rec in r.SubstLookupRecord:
                                rec.LookupListIndex += offset


def make_single_lookup(mapping: dict, flags: int = 0):
    st = ot.SingleSubst()
    st.mapping = mapping
    return buildLookup([st], flags=flags)


def make_mult_lookup(mapping: dict, flags: int = 0):
    st = ot.MultipleSubst()
    st.Format = 1
    st.mapping = mapping
    return buildLookup([st], flags=flags)


def make_class_def(class_map: dict):
    cd = ot.ClassDef()
    cd.classDefs = class_map
    return cd


def make_chain_fmt2_subtable(
    gmap: dict,
    input_class_map: dict,
    backtrack_class_map: dict,
    lookahead_class_map: dict,
    rules_by_first_class: dict,
    coverage_glyphs: list,
):
    """Build a single ChainContextSubst Format 2 subtable.
    rules_by_first_class: {first_input_class_id: [(bt_classes, inp_classes[1:], la_classes, [(seq_idx, lk_idx), ...]), ...]}
    """
    st = ot.ChainContextSubst()
    st.Format = 2
    st.Coverage = buildCoverage(sorted(set(coverage_glyphs), key=gmap.__getitem__), gmap)
    st.BacktrackClassDef = make_class_def(backtrack_class_map)
    st.InputClassDef = make_class_def(input_class_map)
    st.LookAheadClassDef = make_class_def(lookahead_class_map)

    max_cls = max(rules_by_first_class.keys()) if rules_by_first_class else 0
    class_sets = [None] * (max_cls + 1)
    for cls_id, rule_list in rules_by_first_class.items():
        cs = ot.ChainSubClassSet()
        cs.ChainSubClassRule = []
        for bt, inp_tail, la, actions in rule_list:
            r = ot.ChainSubClassRule()
            r.Backtrack = list(bt)
            r.Input = list(inp_tail)
            r.LookAhead = list(la)
            recs = []
            # Apply in descending SequenceIndex so MultipleSubst expansion never shifts earlier indices!
            for seq_idx, lk_idx in sorted(actions, reverse=True):
                rec = ot.SubstLookupRecord()
                rec.SequenceIndex = seq_idx
                rec.LookupListIndex = lk_idx
                recs.append(rec)
            r.SubstLookupRecord = recs
            cs.ChainSubClassRule.append(r)
        cs.ChainSubClassRuleCount = len(cs.ChainSubClassRule)
        class_sets[cls_id] = cs

    st.ChainSubClassSet = class_sets
    st.ChainSubClassSetCount = len(class_sets)
    return st


def wrap_extension_lookup(subtables: list, flags: int = 0):
    """Wrap subtables in LookupType 7 (ExtensionSubst) so GSUB can exceed 64KB seamlessly."""
    ext_subtables = []
    for st in subtables:
        ext = ot.ExtensionSubst()
        ext.Format = 1
        ext.ExtensionLookupType = 6  # ChainContextSubst
        ext.ExtSubTable = st
        ext_subtables.append(ext)
    lk = ot.Lookup()
    lk.LookupType = 7
    lk.LookupFlag = flags
    lk.SubTable = ext_subtables
    lk.SubTableCount = len(ext_subtables)
    return lk


def build_chunked_chain_subtables(
    gmap: dict,
    input_class_map: dict,
    backtrack_class_map: dict,
    lookahead_class_map: dict,
    rules_by_first_class: dict,
    max_bytes_est: int = 44000,
):
    """Split a large rules_by_first_class dict into <64KB Format 2 subtables cleanly!
    Each subtable gets a disjoint subset of first-input classes (or splits a huge single class into subtables).
    """
    # Map class_id -> list of glyphs in that class
    cls_to_glyphs = defaultdict(list)
    for g, cid in input_class_map.items():
        cls_to_glyphs[cid].append(g)

    def rule_bytes(rule):
        bt, inp_tail, la, acts = rule
        return 10 + 2 * (len(bt) + len(inp_tail) + len(la)) + 4 * len(acts)

    # Overhead for Coverage + 3 ClassDefs + ClassSet array
    base_overhead = 2000

    subtables = []
    cur_buckets = defaultdict(list)
    cur_cov = []
    cur_bytes = base_overhead

    def flush():
        nonlocal cur_buckets, cur_cov, cur_bytes
        if not cur_buckets:
            return
        subtables.append(
            make_chain_fmt2_subtable(
                gmap,
                input_class_map,
                backtrack_class_map,
                lookahead_class_map,
                cur_buckets,
                cur_cov,
            )
        )
        cur_buckets = defaultdict(list)
        cur_cov = []
        cur_bytes = base_overhead

    for cls_id in sorted(rules_by_first_class.keys()):
        rlist = rules_by_first_class[cls_id]
        # Stream rules for this class, flushing whenever a single subtable approaches 44 KB
        for r in rlist:
            rb = rule_bytes(r)
            if cur_bytes + rb > max_bytes_est and cur_buckets:
                flush()
            if cls_id not in cur_buckets:
                cur_cov.extend(cls_to_glyphs[cls_id])
                cur_bytes += 4
            cur_buckets[cls_id].append(r)
            cur_bytes += rb
    flush()
    return subtables


# ---------------------------------------------------------------------------
# 3. Font compilation
# ---------------------------------------------------------------------------
def add_empty_glyph(font: TTFont, name: str, gdef_class: int = 1):
    glyf = font["glyf"]
    hmtx = font["hmtx"]
    glyf[name] = Glyph()
    hmtx[name] = (0, 0)
    font["GDEF"].table.GlyphClassDef.classDefs[name] = gdef_class


def add_colr_palettes(font: TTFont):
    """Add COLR v0 + CPAL so web/apps can optionally tint harakat while defaulting to black ink."""
    glyf = font["glyf"]
    # All pure harakat marks + precomposed shadda+haraka + lowered marks in Kitab
    mark_glyphs = {
        "uni064B", "uni064C", "uni064D", "uni064D.lowered", "uni064E", "uni064F",
        "uni0650", "uni0650.lowered", "uni0651", "uni0652",
        "uni0651064B", "uni0651064C", "uni0651064D", "uni0651064E", "uni0651064F", "uni06510650",
    }
    layers = {}
    for g in sorted(mark_glyphs):
        if g in glyf and glyf[g].numberOfContours != 0:
            layers[g] = [(g, 0)]  # Palette index 0

    # Palettes:
    #   0: Classic Foreground (black-ish / ink — wait: CPAL entries are RGBA; use 0xFFFF in COLR?
    #      No, if we put colorIndex=0 in COLR, then Palette 0 sets the default color!
    #      Even better: Palette 0 = Subtle Royal Blue? No, for desktop Word/Notes/dark-mode,
    #      make Palette 0 = Subtle Indigo-Slate or Classic Dark? Wait: on dark backgrounds, fixed black is invisible!
    #      If we make Palette 0 = Vivid Blue (#2563EB) OR keep Palette 0 = Foreground?
    #      Wait: in COLR v0, colorIndex 0xFFFF means "foreground color" (can't be overridden by font-palette).
    #      If we want font-palette to work in CSS, colorIndex MUST be 0 (not 0xFFFF), AND we define:
    #        Palette 0 (default): Soft Azure (#2563EB) — visible on BOTH light AND dark backgrounds,
    #                             immediately signals "live auto-tashkeel writing aid"!
    #        Palette 1 (dark/ink): Deep Ink (#111827)
    #        Palette 2 (light ink for dark mode): Soft White (#F3F4F6)
    #        Palette 3 (warm amber): Amber (#D97706)
    #        Palette 4 (emerald): Emerald (#059669)
    palettes = [
        [(0x25 / 255, 0x63 / 255, 0xEB / 255, 1.0)],  # 0: Default Writing-Aid Blue (legible on light & dark!)
        [(0x11 / 255, 0x18 / 255, 0x27 / 255, 1.0)],  # 1: Classic Black Ink (light bg)
        [(0xF3 / 255, 0xF4 / 255, 0xF6 / 255, 1.0)],  # 2: Classic White Ink (dark bg)
        [(0xD9 / 255, 0x77 / 255, 0x06 / 255, 1.0)],  # 3: Warm Amber
        [(0x05 / 255, 0x96 / 255, 0x69 / 255, 1.0)],  # 4: Emerald Green
    ]
    font["COLR"] = buildCOLR(layers, version=0)
    font["CPAL"] = buildCPAL(palettes)


def set_font_metadata(font: TTFont, family: str = "Tashkeel Kitab"):
    name_tbl = font["name"]
    entries = {
        1: family,
        2: "Regular",
        3: f"1.000;TSKL;{family.replace(' ', '')}-Regular",
        4: f"{family} Regular",
        5: "Version 1.000",
        6: f"{family.replace(' ', '')}-Regular",
        10: "OpenType live Arabic auto-diacritization writing-aid font based on Kitab (SIL OFL) and trained on Tashkeela.",
        16: family,
        17: "Regular",
    }
    for nid, val in entries.items():
        name_tbl.setName(val, nid, 3, 1, 0x0409)
        name_tbl.setName(val, nid, 1, 0, 0)


def compile_font(base_font_path: Path, model: dict, out_ttf: Path, out_woff2: Path):
    t0 = time.time()
    font = TTFont(base_font_path)
    font.flavor = None

    # Nominal Arabic glyph names in Kitab
    A = [f"uni{ord(c):04X}" for c in ARABIC_LETTERS]
    # Temporary state glyph families (36 each)
    L = {k: [f"{g}.L{k}" for g in A] for k in range(1, 10)}  # L1..L8 exact len, L9 len>=9
    E = [f"{g}.E" for g in A]      # word-end (len>=2)
    DM = [f"{g}.DM" for g in A]    # mid-word done
    DS = [f"{g}.DS" for g in A]    # word-start done (len>=2)
    DE = [f"{g}.DE" for g in A]    # word-end done (len>=2)
    DSE = [f"{g}.DSE" for g in A]  # 1-char word done

    # Blank zero-width mark glyph for ss01 / ss02 hiding
    BLANK_MARK = "tashkeel.blank"

    # Register all temporary glyphs + blank mark glyph
    order = list(font.getGlyphOrder())
    new_base_glyphs = []
    for k in range(1, 10):
        new_base_glyphs.extend(L[k])
    new_base_glyphs.extend(E + DM + DS + DE + DSE)

    for g in new_base_glyphs:
        order.append(g)
        add_empty_glyph(font, g, gdef_class=1)
    order.append(BLANK_MARK)
    add_empty_glyph(font, BLANK_MARK, gdef_class=3)  # Mark

    font.setGlyphOrder(order)
    font["glyf"].glyphOrder = order
    gmap = font.getReverseGlyphMap()

    # Map every temporary/nominal glyph to its done-equivalent (preserving boundary role!)
    to_done = {}
    for i in range(36):
        to_done[A[i]] = DM[i]
        to_done[E[i]] = DE[i]
        to_done[L[1][i]] = DSE[i]
        for k in range(2, 10):
            to_done[L[k][i]] = DS[i]

    # ------------------------------------------------------------------
    # Build atomic helper sub-lookups (indices 0..14):
    #   Each diacritic class d -> flips glyph g to [to_done[g], *marks(d)]
    # ------------------------------------------------------------------
    lookups = []
    diac_lk_idx = {}
    for d in DIAC_CLASSES:
        marks = DIAC_TO_MARK_GLYPHS[d]
        if not marks:
            lk = make_single_lookup(dict(to_done), flags=0)
        else:
            lk = make_mult_lookup({g: [dg] + marks for g, dg in to_done.items()}, flags=0)
        diac_lk_idx[d] = len(lookups)
        lookups.append(lk)

    # Helper sub-lookups for Pass 0 (word start/length & word end tagging):
    #   a_to_Lk[k]: A[i] -> L[k][i]
    #   a_to_E:     A[i] -> E[i]
    a_to_L_idx = {}
    for k in range(1, 10):
        a_to_L_idx[k] = len(lookups)
        lookups.append(make_single_lookup({A[i]: L[k][i] for i in range(36)}, flags=0))
    a_to_E_idx = len(lookups)
    lookups.append(make_single_lookup({A[i]: E[i] for i in range(36)}, flags=0))
    # Helper sub-lookup for Pass 1 (protect user-typed marks): any glyph -> to_done[g]
    protect_done_idx = diac_lk_idx[""]  # Already maps g -> to_done[g]!

    # Track main ccmp lookups we prepend (only top-level lookups!)
    ccmp_main_indices = []

    # ------------------------------------------------------------------
    # PASS 0A: Tag word-start letters with exact length (@L1..@L9) [IgnoreMarks]
    #   Rule 0 (ignore): Backtrack=[any Arabic], Input=[@A] -> skip (mid-word!)
    #   Rules 1..9: Input=[@A], LookAhead=[@A * (k-1)] longest-first -> @L_k!
    # ------------------------------------------------------------------
    all_A_set = set(A)
    p0a_bt = {g: 1 for g in A + [x for k in range(1, 10) for x in L[k]]}
    p0a_inp = {g: 1 for g in A}
    p0a_la = {g: 1 for g in A}
    p0a_rules = {
        1: [
            # Ignore mid-word letters (preceded by any Arabic letter)
            ([1], [], [], []),
            # Word-start of length >= 9 (followed by 8+ Arabic letters)
            ([], [], [1] * 8, [(0, a_to_L_idx[9])]),
            ([], [], [1] * 7, [(0, a_to_L_idx[8])]),
            ([], [], [1] * 6, [(0, a_to_L_idx[7])]),
            ([], [], [1] * 5, [(0, a_to_L_idx[6])]),
            ([], [], [1] * 4, [(0, a_to_L_idx[5])]),
            ([], [], [1] * 3, [(0, a_to_L_idx[4])]),
            ([], [], [1] * 2, [(0, a_to_L_idx[3])]),
            ([], [], [1] * 1, [(0, a_to_L_idx[2])]),
            ([], [], [],      [(0, a_to_L_idx[1])]),
        ]
    }
    st_p0a = make_chain_fmt2_subtable(gmap, p0a_inp, p0a_bt, p0a_la, p0a_rules, A)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p0a], flags=IGNORE_MARKS))

    # ------------------------------------------------------------------
    # PASS 0B: Tag word-end letters (@E) for words of length >= 2 [IgnoreMarks]
    #   Only triggers on @A (so @L1 is untouched — it's already both start & end!)
    #   Rule 0 (ignore): Input=[@A], LookAhead=[@A] -> skip (not last letter!)
    #   Rule 1:          Input=[@A] -> @E!
    # ------------------------------------------------------------------
    p0b_rules = {
        1: [
            ([], [], [1], []),
            ([], [], [],  [(0, a_to_E_idx)]),
        ]
    }
    st_p0b = make_chain_fmt2_subtable(gmap, p0a_inp, {}, p0a_la, p0b_rules, A)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p0b], flags=IGNORE_MARKS))

    # ------------------------------------------------------------------
    # PASS 1: Protect letters already followed by a user-typed diacritic [flags=0!]
    #   If ANY untagged/start/end Arabic glyph is followed by a user mark -> to_done[g]!
    # ------------------------------------------------------------------
    p1_glyphs = list(to_done.keys())
    p1_inp = {g: 1 for g in p1_glyphs}
    p1_la = {m: 1 for m in USER_MARK_GLYPHS}
    p1_rules = {1: [([], [], [1], [(0, protect_done_idx)])]}
    st_p1 = make_chain_fmt2_subtable(gmap, p1_inp, {}, p1_la, p1_rules, p1_glyphs)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p1], flags=0))

    # ------------------------------------------------------------------
    # Shared class maps for Bigrams & Word Lexicon!
    #   Input classes:
    #     1..36:   A[i]  (mid-word)
    #     37..72:  E[i]  (word-end)
    #     73..396: L[k][i]  (start of word len k=1..9 -> 73 + (k-1)*36 + i)
    # ------------------------------------------------------------------
    word_inp_cls = {}
    for i in range(36):
        word_inp_cls[A[i]] = 1 + i
        word_inp_cls[E[i]] = 37 + i
        for k in range(1, 10):
            word_inp_cls[L[k][i]] = 73 + (k - 1) * 36 + i

    def word_input_classes(w: str):
        n = len(w)
        lk = min(n, 9)
        cls0 = 73 + (lk - 1) * 36 + LETTER_TO_IDX[w[0]]
        if n == 1:
            return cls0, []
        tail = [1 + LETTER_TO_IDX[ch] for ch in w[1:-1]] + [37 + LETTER_TO_IDX[w[-1]]]
        return cls0, tail

    # Space glyphs for bigram boundaries
    space_glyphs = [g for g in ("space", "uni00A0") if g in gmap]

    # Prev-bigram Backtrack classes:
    #   1: space
    #   2..37:  word-start forms of letter i (L1..L9, DS, DSE)
    #   38..73: non-start forms of letter i (A, E, DM, DE)
    prev_bt_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for k in range(1, 10):
            prev_bt_cls[L[k][i]] = 2 + i
        prev_bt_cls[DS[i]] = 2 + i
        prev_bt_cls[DSE[i]] = 2 + i
        for g in (A[i], E[i], DM[i], DE[i]):
            prev_bt_cls[g] = 38 + i

    def prev_word_bt_classes(pw: str):
        # Reverse order! Closest to Input[0] first: [space, pw[-1], ..., pw[0]]
        res = [1]
        if len(pw) == 1:
            res.append(2 + LETTER_TO_IDX[pw[0]])
        else:
            for idx in range(len(pw) - 1, 0, -1):
                res.append(38 + LETTER_TO_IDX[pw[idx]])
            res.append(2 + LETTER_TO_IDX[pw[0]])
        return res

    # Next-bigram LookAhead classes:
    #   1: space
    #   2..37:  word-end forms of letter i (E, L1, DE, DSE)
    #   38..73: non-end forms of letter i (A, L2..L9, DM, DS)
    next_la_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for g in (E[i], L[1][i], DE[i], DSE[i]):
            next_la_cls[g] = 2 + i
        for k in range(2, 10):
            next_la_cls[L[k][i]] = 38 + i
        for g in (A[i], DM[i], DS[i]):
            next_la_cls[g] = 38 + i

    def next_word_la_classes(nw: str):
        res = [1]
        if len(nw) == 1:
            res.append(2 + LETTER_TO_IDX[nw[0]])
        else:
            for idx in range(0, len(nw) - 1):
                res.append(38 + LETTER_TO_IDX[nw[idx]])
            res.append(2 + LETTER_TO_IDX[nw[-1]])
        return res

    # ------------------------------------------------------------------
    # PASS 2A: Prev-word Bigrams (prev_word + space + word) [IgnoreMarks]
    # ------------------------------------------------------------------
    p2a_buckets = defaultdict(list)
    for pw, w, d in model["prev_bigrams"]:
        c0, tail = word_input_classes(w)
        bt = prev_word_bt_classes(pw)
        acts = [(pos, diac_lk_idx[d[pos]]) for pos in range(len(w))]
        p2a_buckets[c0].append((bt, tail, [], acts))
    st_p2a = build_chunked_chain_subtables(gmap, word_inp_cls, prev_bt_cls, {}, p2a_buckets)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(st_p2a, flags=IGNORE_MARKS))
    print(f"  Pass 2A (Prev Bigrams): {len(model['prev_bigrams']):,} rules -> {len(st_p2a)} subtables")

    # ------------------------------------------------------------------
    # PASS 2B: Next-word Bigrams (word + space + next_word) [IgnoreMarks]
    # ------------------------------------------------------------------
    p2b_buckets = defaultdict(list)
    for w, nw, d in model["next_bigrams"]:
        c0, tail = word_input_classes(w)
        la = next_word_la_classes(nw)
        acts = [(pos, diac_lk_idx[d[pos]]) for pos in range(len(w))]
        p2b_buckets[c0].append(([], tail, la, acts))
    st_p2b = build_chunked_chain_subtables(gmap, word_inp_cls, {}, next_la_cls, p2b_buckets)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(st_p2b, flags=IGNORE_MARKS))
    print(f"  Pass 2B (Next Bigrams): {len(model['next_bigrams']):,} rules -> {len(st_p2b)} subtables")

    # ------------------------------------------------------------------
    # PASS 3: Pruned High-Frequency Word Lexicon [IgnoreMarks]
    #   Only emits SubstLookupRecords for positions that DIFFER from CharNG!
    #   (Remaining positions stay non-done and are identically filled by Pass 4!)
    #   Note: All rules in Pass 3 are strictly disjoint full words (disambiguated by L1..L9 + E),
    #   so chunking into multiple subtables within ONE lookup has ZERO cross-match risk!
    # ------------------------------------------------------------------
    p3_buckets = defaultdict(list)
    # Sort longer words first within L9 bucket just for safety
    for w, (full_d, diffs) in sorted(model["pruned_lex"].items(), key=lambda kv: (-len(kv[0]), kv[0])):
        c0, tail = word_input_classes(w)
        acts = [(pos, diac_lk_idx[diac]) for pos, diac in diffs]
        p3_buckets[c0].append(([], tail, [], acts))
    st_p3 = build_chunked_chain_subtables(gmap, word_inp_cls, {}, {}, p3_buckets)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(st_p3, flags=IGNORE_MARKS))
    print(f"  Pass 3  (Pruned Lex):   {len(model['pruned_lex']):,} rules -> {len(st_p3)} subtables")

    # ------------------------------------------------------------------
    # PASS 4: Pruned Character N-gram Backoff Cascade [IgnoreMarks]
    #   Boundary-aware classes for EVERY token tag in {'c', '^c', 'c$', '^c$'}:
    #     1..36:    mid-word 'c'        (A[i] for input; A[i], DM[i] for bt/la)
    #     37..72:   word-start '^c'     (L2..L9[i] for input; L2..L9[i], DS[i] for bt/la)
    #     73..108:  word-end 'c$'       (E[i] for input; E[i], DE[i] for bt/la)
    #     109..144: 1-char word '^c$'   (L1[i] for input; L1[i], DSE[i] for bt/la)
    # ------------------------------------------------------------------
    ng_inp_cls = {}
    ng_ctx_cls = {}
    for i in range(36):
        # mid
        ng_inp_cls[A[i]] = 1 + i
        ng_ctx_cls[A[i]] = 1 + i
        ng_ctx_cls[DM[i]] = 1 + i
        # start (len >= 2)
        for k in range(2, 10):
            ng_inp_cls[L[k][i]] = 37 + i
            ng_ctx_cls[L[k][i]] = 37 + i
        ng_ctx_cls[DS[i]] = 37 + i
        # end (len >= 2)
        ng_inp_cls[E[i]] = 73 + i
        ng_ctx_cls[E[i]] = 73 + i
        ng_ctx_cls[DE[i]] = 73 + i
        # single-char word
        ng_inp_cls[L[1][i]] = 109 + i
        ng_ctx_cls[L[1][i]] = 109 + i
        ng_ctx_cls[DSE[i]] = 109 + i

    def tok_to_ng_cls(tok: str) -> int:
        if tok.startswith("^") and tok.endswith("$"):
            return 109 + LETTER_TO_IDX[tok[1]]
        elif tok.startswith("^"):
            return 37 + LETTER_TO_IDX[tok[1]]
        elif tok.endswith("$"):
            return 73 + LETTER_TO_IDX[tok[0]]
        else:
            return 1 + LETTER_TO_IDX[tok[0]]

    # Finest to coarsest (5C -> 4R -> 4L -> 3C -> 3R -> 3L -> 2R -> 2L -> 1)
    # Must match exact reverse order of `specs` in train_model!
    ng_order = [
        ("5C", 2),
        ("4R", 1),
        ("4L", 2),
        ("3C", 1),
        ("3R", 0),
        ("3L", 2),
        ("2R", 0),
        ("2L", 1),
    ]
    char_tables = model["char_tables"]
    tot_ng_st = 0
    for level, tpos in ng_order:
        tbl = char_tables[level]
        if not tbl:
            continue
        buckets = defaultdict(list)
        for key, diac in tbl.items():
            c0 = tok_to_ng_cls(key[tpos])
            # Backtrack is tokens BEFORE tpos in REVERSE order!
            bt = [tok_to_ng_cls(key[j]) for j in range(tpos - 1, -1, -1)]
            # LookAhead is tokens AFTER tpos in forward order!
            la = [tok_to_ng_cls(key[j]) for j in range(tpos + 1, len(key))]
            buckets[c0].append((bt, [], la, [(0, diac_lk_idx[diac])]))
        sts = build_chunked_chain_subtables(gmap, ng_inp_cls, ng_ctx_cls, ng_ctx_cls, buckets)
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup(sts, flags=IGNORE_MARKS))
        tot_ng_st += len(sts)

    # Level "1" (unigram default for any remaining untagged glyph):
    # Direct SingleSubst / MultipleSubst lookup! (Zero context overhead!)
    lvl1_map = {}
    for g, cid in ng_inp_cls.items():
        # Reverse-map cid back to token string
        if cid <= 36:
            tok = ARABIC_LETTERS[cid - 1]
        elif cid <= 72:
            tok = "^" + ARABIC_LETTERS[cid - 37]
        elif cid <= 108:
            tok = ARABIC_LETTERS[cid - 73] + "$"
        else:
            tok = "^" + ARABIC_LETTERS[cid - 109] + "$"
        diac = char_tables["1"].get((tok,), "")
        marks = DIAC_TO_MARK_GLYPHS[diac]
        lvl1_map[g] = [to_done[g]] + marks
    ccmp_main_indices.append(len(lookups))
    lookups.append(make_mult_lookup(lvl1_map, flags=0))
    print(f"  Pass 4  (CharNG):       {sum(len(v) for v in char_tables.values()):,} rules -> {tot_ng_st + 1} subtables")

    # ------------------------------------------------------------------
    # PASS 5: Cleanup — map ALL temporary letter variants back to real Kitab @A [flags=0]
    # ------------------------------------------------------------------
    cleanup_map = {}
    for i in range(36):
        for g in (E[i], DM[i], DS[i], DE[i], DSE[i]):
            cleanup_map[g] = A[i]
        for k in range(1, 10):
            cleanup_map[L[k][i]] = A[i]
    ccmp_main_indices.append(len(lookups))
    lookups.append(make_single_lookup(cleanup_map, flags=0))

    # ------------------------------------------------------------------
    # Prepend our lookups to Kitab's GSUB table!
    # ------------------------------------------------------------------
    gsub = font["GSUB"].table
    offset = len(lookups)
    shift_gsub_lookups(gsub, offset)
    gsub.LookupList.Lookup = lookups + gsub.LookupList.Lookup

    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "ccmp":
            fr.Feature.LookupListIndex = ccmp_main_indices + fr.Feature.LookupListIndex

    # ------------------------------------------------------------------
    # Bonus Stylistic Sets (appended at END of GSUB, after rlig & calt):
    #   ss01: Internal Vowels Only (hide word-final case ending marks, keep shadda!)
    #   ss02: Hide ALL harakat (raw view)
    # ------------------------------------------------------------------
    all_kitab_marks = [
        g for g in (
            "uni064B", "uni064C", "uni064D", "uni064D.lowered", "uni064E", "uni064F",
            "uni0650", "uni0650.lowered", "uni0651", "uni0652",
            "uni0651064B", "uni0651064C", "uni0651064D", "uni0651064E", "uni0651064F", "uni06510650",
            "uni0654064E", "uni0654064F",
        )
        if g in gmap
    ]
    # Find all Kitab Arabic base/ligature glyphs (class 1 or 2 in GDEF with uni06.. names)
    gdef_classes = font["GDEF"].table.GlyphClassDef.classDefs
    all_kitab_arabic_bases = [
        g for g in order
        if g.startswith("uni06") and gdef_classes.get(g, 1) in (1, 2) and g not in all_kitab_marks
        and not g.endswith((".E", ".DM", ".DS", ".DE", ".DSE"))
        and not re.search(r"\.L\d$", g)
    ]

    # ss01 sub-lookup: strip case-ending vowel (shadda+vowel -> shadda; hamza+vowel -> hamza; vowel -> BLANK_MARK)
    ss01_strip_map = {}
    for g in ("uni064B", "uni064C", "uni064D", "uni064D.lowered", "uni064E", "uni064F", "uni0650", "uni0650.lowered", "uni0652"):
        if g in gmap:
            ss01_strip_map[g] = BLANK_MARK
    for g in ("uni0651064B", "uni0651064C", "uni0651064D", "uni0651064E", "uni0651064F", "uni06510650"):
        if g in gmap:
            ss01_strip_map[g] = "uni0651"
    for g in ("uni0654064E", "uni0654064F"):
        if g in gmap:
            ss01_strip_map[g] = "uni0654"
    ss01_sub_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(make_single_lookup(ss01_strip_map, flags=0))

    # ss01 main lookup: ignore mark followed by any Arabic base glyph (skip non-final letters);
    # otherwise (end of word!) apply ss01_strip_map!
    ss01_inp = {g: 1 for g in ss01_strip_map}
    ss01_la = {g: 1 for g in all_kitab_arabic_bases}
    for m in all_kitab_marks + ["uni0654", "uni0655", "uni0653.small"]:
        if m in gmap and m not in ss01_la:
            ss01_la[m] = 2
    ss01_rules = {
        1: [
            # Followed by Arabic base -> inside word -> ignore!
            ([], [], [1], []),
            # Followed by another mark then Arabic base -> inside word -> ignore!
            ([], [], [2, 1], []),
            # Otherwise: word-final -> strip case ending!
            ([], [], [], [(0, ss01_sub_idx)]),
        ]
    }
    st_ss01 = make_chain_fmt2_subtable(gmap, ss01_inp, {}, ss01_la, ss01_rules, list(ss01_strip_map.keys()))
    ss01_main_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(wrap_extension_lookup([st_ss01], flags=0))

    # ss02: hide ALL harakat marks (preserving hamza on أ/إ!)
    ss02_map = {g: BLANK_MARK for g in all_kitab_marks if not g.startswith("uni0654")}
    for g in ("uni0654064E", "uni0654064F"):
        if g in gmap:
            ss02_map[g] = "uni0654"
    ss02_main_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(make_single_lookup(ss02_map, flags=0))

    # Attach ss01 and ss02 to all ScriptRecords (DFLT and arab)
    def add_feature_record(tag: str, lk_indices: list):
        fr = ot.FeatureRecord()
        fr.FeatureTag = tag
        fr.Feature = ot.Feature()
        fr.Feature.FeatureParams = None
        fr.Feature.LookupListIndex = lk_indices
        fr.Feature.LookupCount = len(lk_indices)
        f_idx = len(gsub.FeatureList.FeatureRecord)
        gsub.FeatureList.FeatureRecord.append(fr)
        gsub.FeatureList.FeatureCount = len(gsub.FeatureList.FeatureRecord)
        for sr in gsub.ScriptList.ScriptRecord:
            if sr.Script.DefaultLangSys:
                sr.Script.DefaultLangSys.FeatureIndex.append(f_idx)
                sr.Script.DefaultLangSys.FeatureCount = len(sr.Script.DefaultLangSys.FeatureIndex)
            for lr in sr.Script.LangSysRecord:
                lr.LangSys.FeatureIndex.append(f_idx)
                lr.LangSys.FeatureCount = len(lr.LangSys.FeatureIndex)

    add_feature_record("ss01", [ss01_main_idx])
    add_feature_record("ss02", [ss02_main_idx])
    gsub.LookupList.LookupCount = len(gsub.LookupList.Lookup)

    # Add COLR / CPAL palettes + metadata
    add_colr_palettes(font)
    set_font_metadata(font, "Tashkeel Kitab")

    # Drop DSIG if present (signature invalid after modification)
    if "DSIG" in font:
        del font["DSIG"]

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    font.flavor = None
    font.save(out_ttf)
    ttf_kb = out_ttf.stat().st_size / 1024

    font.flavor = "woff2"
    font.save(out_woff2)
    woff2_kb = out_woff2.stat().st_size / 1024

    print(
        f"Built {out_ttf.name} ({ttf_kb:,.1f} KB) and {out_woff2.name} ({woff2_kb:,.1f} KB) "
        f"with {len(font.getGlyphOrder()):,} glyphs, {len(gsub.LookupList.Lookup)} GSUB lookups in {time.time() - t0:.1f}s!"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=Path, default=Path("data/train.txt"))
    ap.add_argument("--base-font", type=Path, default=Path("base/Kitab-Regular.woff2"))
    ap.add_argument("--out-ttf", type=Path, default=Path("dist/TashkeelKitab.ttf"))
    ap.add_argument("--out-woff2", type=Path, default=Path("dist/TashkeelKitab.woff2"))
    ap.add_argument("--lex-k", type=int, default=45000)
    ap.add_argument("--prev-bi", type=int, default=10000)
    ap.add_argument("--next-bi", type=int, default=4000)
    ap.add_argument("--char-min-gain", type=int, default=6)
    ap.add_argument("--cache", type=Path, default=Path("data/model_cache.pkl"))
    ap.add_argument("--retrain", action="store_true")
    args = ap.parse_args()

    cache_key = (args.lex_k, args.prev_bi, args.next_bi, args.char_min_gain)
    model = None
    if args.cache.exists() and not args.retrain:
        with args.cache.open("rb") as f:
            cached = pickle.load(f)
        if cached.get("key") == cache_key:
            model = cached["model"]
            print(f"Loaded cached trained model from {args.cache}")
    if model is None:
        model = train_model(
            args.train,
            lex_top_k=args.lex_k,
            max_prev_bi=args.prev_bi,
            max_next_bi=args.next_bi,
            char_min_gain=args.char_min_gain,
        )
        with args.cache.open("wb") as f:
            pickle.dump({"key": cache_key, "model": model}, f)
    compile_font(args.base_font, model, args.out_ttf, args.out_woff2)


if __name__ == "__main__":
    main()
