#!/usr/bin/env python3
"""Train and compile TashkeelKitab v2: unified pure-OpenType MSA + 100% Exact Quran font.

Pipeline compiled into GSUB (prepended to ccmp, before Kitab's hamza/joining/rlig):
  Pass 0:    Tag word starts with exact length (@L1..@L9) & word ends (@E) [IgnoreMarks]
  Pass 1:    Protect any letter already followed by a user-typed diacritic (@D_*) [flags=0]
  Pass 2Q-1: Quran Long & Exception overrides (4+ words & shared-phrase disambiguators) [IgnoreMarks]
  Pass 2Q-2: Quran 3-word exact differential overrides (100% of 6,236 ayat) [IgnoreMarks]
  Pass 2Q-3: Quran 2-word ayat exact overrides [IgnoreMarks]
  Pass 2A:   MSA + OOV contextual prev-word bigrams (prev_word + space + word) [IgnoreMarks]
  Pass 2B:   MSA + OOV contextual next-word bigrams (word + space + next_word) [IgnoreMarks]
  Pass 2Q-4: Quran 1-word ayat overrides (28 standalone ayat, after bigrams) [IgnoreMarks]
  Pass 2S:   General Arabic syntactic case rules (prepositions + الـ, بالـ/للـ/كالـ, idafa, إن/أن/لن/كي/لم) [IgnoreMarks]
  Pass 3:    Pruned word lexicon (MSA primary + Tashkeela OOV backoff; preserves Pass 2S/user final marks) [IgnoreMarks]
  Pass 4:    Pruned character n-gram backoff cascade (5C -> 4R -> 4L -> 3C -> 3R -> 3L -> 2R -> 2L -> 1) [IgnoreMarks]
  Pass 5:    Cleanup: revert all temporary @D_*/@L*/@E/space.* glyphs back to Kitab nominal glyphs [flags=0]
  ... followed by Kitab's untouched ccmp -> init/medi/fina -> rlig -> calt -> GPOS mark/mkmk/curs/kern!

Additional OpenType user controls (appended after rlig/calt):
  - ss01: Internal vowels only (hides word-final case endings while keeping shadda & dagger alif)
  - ss02: Raw mode (hides all harakat including dagger alif, preserving hamzas)
  - COLR/CPAL: Palette 0 = Writing-Aid Blue, 1 = Black Ink, 2 = White Ink, 3 = Amber, 4 = Emerald
"""
import argparse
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

FONT_VERSION = "2.100"

ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىيءآأؤإئة"
assert len(ARABIC_LETTERS) == 36 and len(set(ARABIC_LETTERS)) == 36
ARABIC_SET = set(ARABIC_LETTERS)
LETTER_TO_IDX = {ch: i for i, ch in enumerate(ARABIC_LETTERS)}

DIACRITICS = {"\u064b", "\u064c", "\u064d", "\u064e", "\u064f", "\u0650", "\u0651", "\u0652", "\u0670"}
SHADDA = "\u0651"
DAGGER = "\u0670"
WORD_RE = re.compile(f"([{ARABIC_LETTERS}][\u064b-\u0652\u0670]*)+")

# 18 canonical diacritic classes (8 standard harakat + shadda combos + U+0670 dagger alif combos)
DIAC_CLASSES = [
    "",
    "\u064b",              # fathatan
    "\u064c",              # dammatan
    "\u064d",              # kasratan
    "\u064e",              # fatha
    "\u064f",              # damma
    "\u0650",              # kasra
    "\u0651",              # shadda
    "\u0652",              # sukun
    "\u0670",              # dagger alif (مُوسَىٰ, عَلَىٰ)
    "\u064e\u0670",        # fatha + dagger alif (ذَٰلِكَ, الرَّحْمَٰنِ, هَٰذَا)
    "\u0651\u064b",
    "\u0651\u064c",
    "\u0651\u064d",
    "\u0651\u064e",
    "\u0651\u064f",
    "\u0651\u0650",
    "\u0651\u064e\u0670",  # shadda + fatha + dagger alif (اللَّٰهُ, لِلَّٰهِ)
]
DIAC_SET = set(DIAC_CLASSES)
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
    "\u0670": ["uni0670"],
    "\u064e\u0670": ["uni064E", "uni0670"],
    "\u0651\u064b": ["uni0651", "uni064B"],
    "\u0651\u064c": ["uni0651", "uni064C"],
    "\u0651\u064d": ["uni0651", "uni064D"],
    "\u0651\u064e": ["uni0651", "uni064E"],
    "\u0651\u064f": ["uni0651", "uni064F"],
    "\u0651\u0650": ["uni0651", "uni0650"],
    "\u0651\u064e\u0670": ["uni0651", "uni064E", "uni0670"],
}
USER_MARK_GLYPHS = [
    "uni064B", "uni064C", "uni064D", "uni064E", "uni064F",
    "uni0650", "uni0651", "uni0652", "uni0670",
]
IGNORE_MARKS = 0x0008

# General syntactic case particle sets (verified >88–98% precision on MSA train)
BASE_PREPS = (
    "في", "من", "إلى", "على", "عن", "مع", "بين", "قبل", "بعد", "خلال",
    "عبر", "دون", "منذ", "نحو", "ضمن", "ضد", "تحت", "فوق", "أمام", "خلف",
    "حول", "عند", "لدى", "بسبب", "بواسطة", "تجاه", "إزاء", "لدن", "بشأن", "بدون",
)
SYN_PREPS = sorted(set(BASE_PREPS) | {"و" + p for p in BASE_PREPS} | {"ف" + p for p in BASE_PREPS})
SYN_ACC = sorted({"إن", "لكن", "لعل", "ليت", "وإن", "ولكن", "فإن", "فلعل"})
SYN_AN = sorted({"أن", "وأن", "فأن"})
SYN_SUBJ = sorted({"لن", "كي", "لكي", "ولن", "فلن"})
SYN_JUSS = sorted({"لم", "ولم", "فلم"})

SYN_PREPS_SET = set(SYN_PREPS)
SYN_ACC_SET = set(SYN_ACC) | set(SYN_AN)
SYN_SUBJ_SET = set(SYN_SUBJ) | set(SYN_AN)
SYN_JUSS_SET = set(SYN_JUSS)
DECL_BAD_END = set("اىيآو")
VERB_BAD_END = set("اىيآوة")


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
            for seg in line.split(" | "):
                words = []
                for m in WORD_RE.finditer(seg):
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


def is_decl_al(u: str) -> bool:
    return (
        u.startswith("ال")
        and 4 <= len(u) <= 12
        and u[-1] not in DECL_BAD_END
        and not u.endswith(("ين", "ون", "ان"))
    )


def is_attached_prep_al(u: str) -> bool:
    for pfx in ("بال", "كال", "لل", "وبال", "وكال", "ولل", "فبال", "فلل"):
        if u.startswith(pfx) and len(pfx) + 2 <= len(u) <= 12:
            return u[-1] not in DECL_BAD_END and not u.endswith(("ين", "ون", "ان"))
    return False


def is_decl_idafa_head(u: str) -> bool:
    return (
        not u.startswith("ال")
        and 3 <= len(u) <= 12
        and u[-1] not in DECL_BAD_END
        and not u.endswith(("ين", "ون", "ان"))
    )


def is_impf_verb(u: str, min_len: int = 3) -> bool:
    return (
        min_len <= len(u) <= 12
        and u[0] in "يتنأ"
        and not u.startswith("ال")
        and u[-1] not in VERB_BAD_END
        and not u.endswith(("ين", "ون", "ان"))
    )


def predict_syntax_last(prev_u: str | None, u: str, next_u: str | None) -> str | None:
    """Exact mirror of Pass 2S general syntactic case rules (returns final-letter override or None)."""
    if prev_u in SYN_PREPS_SET and is_decl_al(u):
        return "\u0650"
    if is_attached_prep_al(u):
        return "\u0650"
    if prev_u in SYN_PREPS_SET and is_decl_idafa_head(u) and next_u and next_u.startswith("ال"):
        return "\u0650"
    if prev_u in SYN_ACC_SET and is_decl_al(u):
        return "\u064e"
    if prev_u in SYN_SUBJ_SET and is_impf_verb(u, min_len=4):
        return "\u064e"
    if prev_u in SYN_JUSS_SET and is_impf_verb(u, min_len=3):
        return "\u0650" if (next_u and next_u.startswith("ال")) else "\u0652"
    return None


# ---------------------------------------------------------------------------
# 1. Model training (MSA primary + optional Tashkeela OOV backoff + 100% Quran)
# ---------------------------------------------------------------------------
SPECS = [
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
TARGET_POS_MAP = {"1": 0, "2L": 1, "2R": 0, "3L": 2, "3R": 0, "3C": 1, "4L": 2, "4R": 1, "5C": 2}


def build_quran_rules(quran_tsv: Path, pred_msa_fn):
    """Build globally consistent, tiered exact Quran override rules covering 100.00% of all 6,236 ayat."""
    t0 = time.time()
    verses = []
    for line in quran_tsv.open("r", encoding="utf-8"):
        s, a, txt = line.rstrip("\n").split("\t")
        ws = [parse_word(w) for w in txt.split()]
        verses.append((int(s), int(a), ws))

    # Candidate window shapes (L_words, R_words) ordered shortest-safe first.
    # Prefer (2, 0) [left-only 3-word] BEFORE (1, 1) so each word locks into exact Quranic
    # diacritics live as the user types left-to-right AND partial ayah prefixes work!
    WINDOW_SHAPES = [
        (2, 0), (1, 1), (0, 2),
        (3, 0), (2, 1), (1, 2), (0, 3),
        (4, 0), (3, 1), (2, 2), (1, 3), (0, 4),
        (5, 0), (3, 2), (2, 3), (3, 3), (4, 2), (2, 4), (4, 3), (3, 4), (4, 4),
        (0, 5), (0, 6), (6, 0), (0, 7), (7, 0), (0, 8), (8, 0),
        (5, 3), (3, 5), (5, 4), (4, 5), (5, 5), (6, 5), (5, 6), (6, 6),
        (1, 0), (0, 1),
        (0, 0),
    ]

    # Global index: (L, R) -> {(bt_tuple, u, la_tuple): Counter(gold_d)} across ALL 6,236 ayat
    global_ctx = {}
    for L, R in WINDOW_SHAPES:
        m = defaultdict(Counter)
        for _, _, v in verses:
            n = len(v)
            uv = [x[0] for x in v]
            for i in range(n):
                if i >= L and i + R < n:
                    k = (tuple(uv[i - L : i]), uv[i], tuple(uv[i + 1 : i + 1 + R]))
                    m[k][v[i][1]] += 1
        global_ctx[(L, R)] = m

    # Explicit 4-tier priority structure:
    #   Tier 1 (q_long):  >=4-word rules + explicit longer exceptions to Tier 2/3 overlaps
    #   Tier 2 (q_3w):    3-word rules (globally consistent OR overridden by Tier 1)
    #   Tier 3 (q_2w):    2-word ayat rules (globally consistent OR overridden by Tier 1/2)
    #   Tier 4 (q_1w):    1-word ayat rules (28 standalone ayat; runs AFTER MSA bigrams!)
    q_long = {}   # (bt_tuple, u, la_tuple) -> gold_d
    q_3w = {}     # (bt_tuple, u, la_tuple) -> gold_d
    q_2w = {}     # (bt_tuple, u, la_tuple) -> gold_d
    q_1w = {}     # u -> gold_d

    # First pass: resolve every occurrence where base MSA disagrees with Quran!
    fallback_occ = []
    for s, a, v in verses:
        n = len(v)
        uv = [x[0] for x in v]
        for i, (u, gold_d) in enumerate(v):
            pu = uv[i - 1] if i > 0 else None
            nu = uv[i + 1] if i + 1 < n else None
            if pred_msa_fn(pu, u, nu) == gold_d:
                continue

            resolved = False
            for L, R in WINDOW_SHAPES:
                if n >= 3 and (L + R) < 2:
                    continue
                if n == 2 and (L + R) < 1:
                    continue
                if i >= L and i + R < n:
                    k = (tuple(uv[i - L : i]), u, tuple(uv[i + 1 : i + 1 + R]))
                    if len(global_ctx[(L, R)][k]) == 1:
                        wlen = L + R + 1
                        if wlen >= 4:
                            q_long[k] = gold_d
                        elif wlen == 3:
                            q_3w[k] = gold_d
                        elif wlen == 2:
                            q_2w[k] = gold_d
                        else:
                            q_1w[u] = gold_d
                        resolved = True
                        break
            if not resolved:
                fallback_occ.append((s, a, i, v))

    # Resolve the handful of Ayat that are exact sub-phrases of longer Ayat (e.g. 1:3, 29:62, 44:7, 55:1, 55:3)!
    # Strategy:
    #   1. Place the shorter ayah's full-span rule in its appropriate lower tier (q_3w / q_2w / q_1w).
    #   2. For EVERY occurrence in ANY OTHER ayah where that shorter span matches with a DIFFERENT gold_d,
    #      add a strict higher-tier disambiguator rule (q_long or q_3w) covering the extra surrounding word(s)!
    def add_exception_for_span(bt_span, target_u, la_span, default_d, lower_tier_name):
        L0, R0 = len(bt_span), len(la_span)
        for s2, a2, v2 in verses:
            n2 = len(v2)
            uv2 = [x[0] for x in v2]
            for i2 in range(n2):
                if i2 >= L0 and i2 + R0 < n2:
                    if uv2[i2] == target_u and tuple(uv2[i2 - L0 : i2]) == bt_span and tuple(uv2[i2 + 1 : i2 + 1 + R0]) == la_span:
                        if v2[i2][1] != default_d:
                            # Find shortest strictly larger globally-consistent window around (s2, a2, i2)
                            picked = False
                            for L, R in WINDOW_SHAPES:
                                if L < L0 or R < R0 or (L == L0 and R == R0):
                                    continue
                                if i2 >= L and i2 + R < n2:
                                    k2 = (tuple(uv2[i2 - L : i2]), target_u, tuple(uv2[i2 + 1 : i2 + 1 + R]))
                                    if len(global_ctx[(L, R)][k2]) == 1:
                                        # Put strictly ABOVE lower_tier_name!
                                        if lower_tier_name in ("q_3w", "q_long") or (L + R + 1) >= 4:
                                            q_long[k2] = v2[i2][1]
                                        else:
                                            q_3w[k2] = v2[i2][1]
                                        picked = True
                                        break
                            if not picked:
                                # Full ayah context in q_long!
                                k2 = (tuple(uv2[:i2]), target_u, tuple(uv2[i2 + 1 :]))
                                q_long[k2] = v2[i2][1]

    for s, a, i, v in fallback_occ:
        uv = [x[0] for x in v]
        u, gold_d = v[i]
        n = len(v)
        if n == 1:
            q_1w[u] = gold_d
            add_exception_for_span((), u, (), gold_d, "q_1w")
        elif n == 2:
            bt = tuple(uv[:i])
            la = tuple(uv[i + 1 :])
            q_2w[(bt, u, la)] = gold_d
            add_exception_for_span(bt, u, la, gold_d, "q_2w")
        else:
            # Use full ayah or shortest prefix/suffix span inside this ayah that separates it from exceptions
            # Pick (0, min(n-1, 7)) for pos 0, or full ayah
            bt = tuple(uv[:i])
            la = tuple(uv[i + 1 : min(n, i + 9)])
            k = (bt, u, la)
            # Put this default in q_3w (or q_2w) and its longer super-ayah exception in q_long!
            q_3w[k] = gold_d
            add_exception_for_span(bt, u, la, gold_d, "q_3w")

    # Iterative exact verification across ALL 6,236 ayat!
    # Check that running [q_long -> q_3w -> q_2w -> MSA_bigrams -> q_1w -> MSA_rest] hits 100.000%!
    def sim_quran_lookup(uv, i):
        n = len(uv)
        u = uv[i]
        # Tier 1: q_long (match longest first)
        for tier in (q_long, q_3w, q_2w):
            # Check all (bt, la) lengths present in this tier? Fast lookup via pre-indexed lengths!
            pass

    for iter_round in range(5):
        # Index rules by (tier_idx, u) -> list of (bt, la, d) sorted longest first
        tier_by_u = [defaultdict(list) for _ in range(3)]
        for ti, tdict in enumerate((q_long, q_3w, q_2w)):
            for (bt, u, la), d in tdict.items():
                tier_by_u[ti][u].append((bt, la, d))
            for u in tier_by_u[ti]:
                tier_by_u[ti][u].sort(key=lambda x: -(len(x[0]) + len(x[1])))

        mismatches = []
        for s, a, v in verses:
            n = len(v)
            uv = [x[0] for x in v]
            for i, (u, gold_d) in enumerate(v):
                pred = None
                for ti in range(3):
                    for bt, la, d in tier_by_u[ti].get(u, ()):
                        Lb, Lla = len(bt), len(la)
                        if i >= Lb and i + Lla < n:
                            if tuple(uv[i - Lb : i]) == bt and tuple(uv[i + 1 : i + 1 + Lla]) == la:
                                pred = d
                                break
                    if pred is not None:
                        break
                if pred is None:
                    pu = uv[i - 1] if i > 0 else None
                    nu = uv[i + 1] if i + 1 < n else None
                    # Check MSA bigrams first (matching Pass 2A/2B before Pass 2Q-4)
                    pred = pred_msa_fn(pu, u, nu, q_1w_fallback=q_1w)
                if pred != gold_d:
                    mismatches.append((s, a, i, v, pred))

        if not mismatches:
            break
        # Auto-patch any remaining mismatch cleanly in q_long (or q_3w)!
        for s, a, i, v, _ in mismatches:
            uv = [x[0] for x in v]
            u, gold_d = v[i]
            n = len(v)
            patched = False
            for L, R in WINDOW_SHAPES:
                if n >= 3 and (L + R) < 2:
                    continue
                if n == 2 and (L + R) < 1:
                    continue
                if i >= L and i + R < n:
                    k = (tuple(uv[i - L : i]), u, tuple(uv[i + 1 : i + 1 + R]))
                    if len(global_ctx[(L, R)][k]) == 1:
                        q_long[k] = gold_d
                        patched = True
                        break
            if not patched:
                k = (tuple(uv[:i]), u, tuple(uv[i + 1 :]))
                q_long[k] = gold_d

    assert not mismatches, f"Quran simulator still had {len(mismatches)} mismatches: {mismatches[:5]}"
    print(
        f"Built & verified 100.00% exact Quran engine ({len(verses):,} ayat) in {time.time() - t0:.1f}s: "
        f"q_long={len(q_long):,}, q_3w={len(q_3w):,}, q_2w={len(q_2w):,}, q_1w={len(q_1w):,}"
    )
    return {
        "q_long": list(q_long.items()),
        "q_3w": list(q_3w.items()),
        "q_2w": list(q_2w.items()),
        "q_1w": q_1w,
    }


def select_vocalization(word, counts, predict_char=None):
    """Keep the frequency winner, optionally resolving ties by character agreement."""
    first, frequency = counts.most_common(1)[0]
    if predict_char is None or len(counts) == 1:
        return first
    tied = [marks for marks, n in counts.items() if n == frequency]
    if len(tied) == 1:
        return first
    prediction = predict_char(word)
    # max keeps the first observed spelling if agreement also ties.
    return max(tied, key=lambda marks: sum(a == b for a, b in zip(marks, prediction)))


def train_model(
    msa_train_path: Path,
    tash_train_path: Path | None = None,
    quran_tsv: Path | None = None,
    lex_top_k: int = 120000,
    backoff_lex_k: int = 35000,
    max_prev_bi: int = 15000,
    max_next_bi: int = 10000,
    backoff_prev_bi: int = 4000,
    backoff_next_bi: int = 2000,
    char_min_gain: int = 3,
    max_word_len: int = 12,
    char_tiebreak: bool = True,
):
    t0 = time.time()
    msa_sents = list(iter_sentences(msa_train_path))
    print(f"Loaded {len(msa_sents):,} MSA train segments in {time.time() - t0:.1f}s")

    ng_counts = {name: defaultdict(Counter) for name, _ in SPECS}
    word_counts = Counter()
    word_diac = defaultdict(Counter)
    bi_prev = defaultdict(Counter)
    bi_next = defaultdict(Counter)

    for sent in msa_sents:
        for i, (u, d) in enumerate(sent):
            word_counts[u] += 1
            word_diac[u][d] += 1
            if i > 0:
                bi_prev[(sent[i - 1][0], u)][d] += 1
            if i + 1 < len(sent):
                bi_next[(u, sent[i + 1][0])][d] += 1
            t = tok_word(u)
            for pos, y in enumerate(d):
                for name, fn in SPECS:
                    k = fn(t, pos)
                    if k is not None:
                        ng_counts[name][k][y] += 1

    # Optional Tashkeela OOV backoff (never overrides MSA words or MSA bigrams!)
    b_wc = Counter()
    b_wd = defaultdict(Counter)
    b_bp = defaultdict(Counter)
    b_bn = defaultdict(Counter)
    if tash_train_path and tash_train_path.exists():
        t1 = time.time()
        tash_sents = list(iter_sentences(tash_train_path))
        print(f"Loaded {len(tash_sents):,} Tashkeela OOV-backoff sentences in {time.time() - t1:.1f}s")
        for sent in tash_sents:
            for i, (u, d) in enumerate(sent):
                b_wc[u] += 1
                b_wd[u][d] += 1
                if u not in word_counts:
                    t = tok_word(u)
                    for pos, y in enumerate(d):
                        for name, fn in SPECS:
                            k = fn(t, pos)
                            if k is not None:
                                ng_counts[name][k][y] += 0.25
                if i > 0 and (sent[i - 1][0], u) not in bi_prev:
                    b_bp[(sent[i - 1][0], u)][d] += 1
                if i + 1 < len(sent) and (u, sent[i + 1][0]) not in bi_next:
                    b_bn[(u, sent[i + 1][0])][d] += 1

    # --- A. Pruned Character N-gram cascade ---
    char_tables = {}

    def predict_coarse(t, i, active):
        for name, fn in reversed(SPECS):
            if name not in active:
                continue
            k = fn(t, i)
            if k is not None and k in char_tables[name]:
                return char_tables[name][k]
        return ""

    char_tables["1"] = {}
    for ch in ARABIC_LETTERS:
        for tag in (ch, "^" + ch, ch + "$", "^" + ch + "$"):
            cnt = ng_counts["1"].get((tag,))
            if cnt:
                char_tables["1"][(tag,)] = cnt.most_common(1)[0][0]
            else:
                c_all = ng_counts["1"].get((ch,))
                char_tables["1"][(tag,)] = c_all.most_common(1)[0][0] if c_all else ""

    active = {"1"}
    for name, fn in SPECS[1:]:
        tbl = {}
        tpos = TARGET_POS_MAP[name]
        for key, cnt in ng_counts[name].items():
            tot = sum(cnt.values())
            if tot < char_min_gain:
                continue
            best_y, best_c = cnt.most_common(1)[0]
            coarse_y = predict_coarse(key, tpos, active)
            if best_y != coarse_y and (best_c - cnt.get(coarse_y, 0)) >= char_min_gain:
                tbl[key] = best_y
        char_tables[name] = tbl
        active.add(name)

    # Phonological safeguards for OOV modern words
    for ch in ARABIC_LETTERS:
        if ch not in ("ا", "آ", "ى", "ة"):
            k = (ch, "ة$")
            if k not in char_tables["2R"] or char_tables["2R"][k] in ("\u0652", "\u0650", "\u064f"):
                char_tables["2R"][k] = "\u064e"
    for sun in "تثدذرزسشصضطظلن":
        k3 = ("^ا", "ل", sun)
        if k3 not in char_tables["3C"] or char_tables["3C"][k3] == "\u0652":
            char_tables["3C"][k3] = ""

    def predict_char(u: str):
        t = tok_word(u)
        return tuple(predict_coarse(t, i, active) for i in range(len(u)))

    # --- B. Redundancy-pruned Lexicon (MSA primary + Tashkeela OOV backoff) ---
    tie_predictor = predict_char if char_tiebreak else None
    raw_lex = {}
    for w, _ in word_counts.most_common():
        if 1 <= len(w) <= max_word_len and len(raw_lex) < lex_top_k:
            raw_lex[w] = select_vocalization(w, word_diac[w], tie_predictor)

    # Track words that use dagger alif in MSA so Tashkeela OOV bigrams never overwrite their spelling style
    msa_dagger_words = {w for w, d in raw_lex.items() if any(DAGGER in x for x in d)}

    tash_lex_added = 0
    if b_wc and backoff_lex_k > 0:
        for w, _ in b_wc.most_common():
            if w not in raw_lex and 1 <= len(w) <= max_word_len:
                raw_lex[w] = select_vocalization(w, b_wd[w], tie_predictor)
                tash_lex_added += 1
                if tash_lex_added >= backoff_lex_k:
                    break

    pruned_lex = {}
    for w, d in raw_lex.items():
        cd = predict_char(w)
        if d != cd:
            diffs = [(i, d[i]) for i in range(len(w)) if d[i] != cd[i]]
            pruned_lex[w] = (d, diffs)

    # --- C. High-gain prev & next bigrams (MSA primary + optional Tashkeela OOV) ---
    def rank_bigrams(bdict, is_prev: bool, max_k: int, min_tot: int, min_mg: int, min_ratio: float, skip_dagger: bool = False):
        ranked = []
        for (a, b), cnt in bdict.items():
            pw, w = (a, b) if is_prev else (b, a)
            if not (1 <= len(a) <= 10 and 1 <= len(b) <= max_word_len):
                continue
            if skip_dagger and w in msa_dagger_words:
                continue
            tot = sum(cnt.values())
            if tot < min_tot:
                continue
            top_d, top_c = cnt.most_common(1)[0]
            base_d = raw_lex.get(w) or predict_char(w)
            if top_d != base_d:
                diff_chars = sum(1 for x, y in zip(top_d, base_d) if x != y)
                margin = top_c - cnt.get(base_d, 0)
                if margin >= min_mg and top_c / tot >= min_ratio:
                    ranked.append((margin * diff_chars, margin, a, b, top_d))
        ranked.sort(reverse=True)
        return [(a, b, d) for _, _, a, b, d in ranked[:max_k]]

    prev_bigrams = rank_bigrams(bi_prev, True, max_prev_bi, min_tot=2, min_mg=2, min_ratio=0.62)
    next_bigrams = rank_bigrams(bi_next, False, max_next_bi, min_tot=2, min_mg=2, min_ratio=0.62)

    if b_bp and backoff_prev_bi > 0:
        seen_p = {(a, b) for a, b, _ in prev_bigrams}
        extra_p = [
            x for x in rank_bigrams(b_bp, True, backoff_prev_bi + 2000, min_tot=5, min_mg=4, min_ratio=0.65, skip_dagger=True)
            if (x[0], x[1]) not in seen_p
        ][:backoff_prev_bi]
        prev_bigrams.extend(extra_p)
    if b_bn and backoff_next_bi > 0:
        seen_n = {(a, b) for a, b, _ in next_bigrams}
        extra_n = [
            x for x in rank_bigrams(b_bn, False, backoff_next_bi + 2000, min_tot=5, min_mg=4, min_ratio=0.65, skip_dagger=True)
            if (x[0], x[1]) not in seen_n
        ][:backoff_next_bi]
        next_bigrams.extend(extra_n)

    pbi_map = {(a, b): d for a, b, d in prev_bigrams}
    nbi_map = {(a, b): d for a, b, d in next_bigrams}

    # Exact simulator of MSA Passes [2A -> 2B -> (optional 2Q-1W) -> 2S -> 3 -> 4]
    def pred_msa(prev_u, u, next_u, q_1w_fallback=None):
        if prev_u and (prev_u, u) in pbi_map:
            return pbi_map[(prev_u, u)]
        if next_u and (u, next_u) in nbi_map:
            return nbi_map[(u, next_u)]
        if q_1w_fallback and u in q_1w_fallback:
            return q_1w_fallback[u]
        out = list(raw_lex.get(u) or predict_char(u))
        syn_last = predict_syntax_last(prev_u, u, next_u)
        if syn_last is not None:
            out[-1] = syn_last
        return tuple(out)

    quran_model = None
    if quran_tsv and quran_tsv.exists():
        quran_model = build_quran_rules(quran_tsv, pred_msa)

    print(
        f"Trained full model in {time.time() - t0:.1f}s: "
        f"prev_bi={len(prev_bigrams):,}, next_bi={len(next_bigrams):,}, "
        f"pruned_lex={len(pruned_lex):,} (MSA+TashOOV={tash_lex_added:,}), "
        f"char_ng={sum(len(v) for v in char_tables.values()):,}"
    )
    return {
        "char_tables": char_tables,
        "pruned_lex": pruned_lex,
        "prev_bigrams": prev_bigrams,
        "next_bigrams": next_bigrams,
        "quran": quran_model,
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
    ext_subtables = []
    for st in subtables:
        ext = ot.ExtensionSubst()
        ext.Format = 1
        ext.ExtensionLookupType = 6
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
    cls_to_glyphs = defaultdict(list)
    for g, cid in input_class_map.items():
        cls_to_glyphs[cid].append(g)

    def rule_bytes(rule):
        bt, inp_tail, la, acts = rule
        return 10 + 2 * (len(bt) + len(inp_tail) + len(la)) + 4 * len(acts)

    base_overhead = 2200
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
        for r in rules_by_first_class[cls_id]:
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
    font["glyf"].glyphs[name] = Glyph()
    font["hmtx"][name] = (0, 0)
    font["GDEF"].table.GlyphClassDef.classDefs[name] = gdef_class


def add_colr_palettes(font: TTFont):
    glyf = font["glyf"]
    mark_glyphs = {
        "uni064B", "uni064C", "uni064D", "uni064D.lowered", "uni064E", "uni064F",
        "uni0650", "uni0650.lowered", "uni0651", "uni0652",
        "uni0651064B", "uni0651064C", "uni0651064D", "uni0651064E", "uni0651064F", "uni06510650",
        "uni0670", "uni0670.large", "uni0670.isol", "uni0670.lellah", "uni06510670",
    }
    layers = {}
    for g in sorted(mark_glyphs):
        if g in glyf and glyf[g].numberOfContours != 0:
            layers[g] = [(g, 0)]

    palettes = [
        [(0x25 / 255, 0x63 / 255, 0xEB / 255, 1.0)],  # 0: Default Writing-Aid Blue
        [(0x11 / 255, 0x18 / 255, 0x27 / 255, 1.0)],  # 1: Classic Black Ink
        [(0xF3 / 255, 0xF4 / 255, 0xF6 / 255, 1.0)],  # 2: Classic White Ink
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
        3: f"{FONT_VERSION};TSKL;{family.replace(' ', '')}-Regular",
        4: f"{family} Regular",
        5: f"Version {FONT_VERSION}",
        6: f"{family.replace(' ', '')}-Regular",
        10: "OpenType live Arabic MSA & exact 6,236-ayah Quran auto-diacritization font based on Kitab (SIL OFL).",
        16: family,
        17: "Regular",
    }
    for nid, val in entries.items():
        name_tbl.setName(val, nid, 3, 1, 0x0409)
        name_tbl.setName(val, nid, 1, 0, 0)
    font["head"].fontRevision = float(FONT_VERSION)


def compile_font(base_font_path: Path, model: dict, out_ttf: Path, out_woff2: Path):
    t0 = time.time()
    font = TTFont(base_font_path)
    font.flavor = None

    A = [f"uni{ord(c):04X}" for c in ARABIC_LETTERS]
    L = {k: [f"{g}.L{k}" for g in A] for k in range(1, 10)}
    E = [f"{g}.E" for g in A]
    DM = [f"{g}.DM" for g in A]
    DL = {k: [f"{g}.DL{k}" for g in A] for k in range(2, 10)}  # length-preserving word-start done!
    DE = [f"{g}.DE" for g in A]
    DSE = [f"{g}.DSE" for g in A]
    all_DS = [g for k in range(2, 10) for g in DL[k]]

    # Temporary syntactic space glyphs (Pass 2S) + blank mark glyph (ss01/ss02)
    SP_PREP = "tashkeel.sp.prep"
    SP_ACC = "tashkeel.sp.acc"
    SP_AN = "tashkeel.sp.an"
    SP_SUBJ = "tashkeel.sp.subj"
    SP_JUSS = "tashkeel.sp.juss"
    SYN_SPACES = [SP_PREP, SP_ACC, SP_AN, SP_SUBJ, SP_JUSS]
    BLANK_MARK = "tashkeel.blank"

    order = list(font.getGlyphOrder())
    new_base_glyphs = []
    for k in range(1, 10):
        new_base_glyphs.extend(L[k])
    for k in range(2, 10):
        new_base_glyphs.extend(DL[k])
    new_base_glyphs.extend(E + DM + DE + DSE + SYN_SPACES)

    for g in new_base_glyphs:
        order.append(g)
        add_empty_glyph(font, g, gdef_class=1)
    order.append(BLANK_MARK)
    add_empty_glyph(font, BLANK_MARK, gdef_class=3)

    font.setGlyphOrder(order)
    font["glyf"].glyphOrder = order
    gmap = font.getReverseGlyphMap()

    to_done = {}
    for i in range(36):
        to_done[A[i]] = DM[i]
        to_done[E[i]] = DE[i]
        to_done[L[1][i]] = DSE[i]
        for k in range(2, 10):
            to_done[L[k][i]] = DL[k][i]

    # Atomic helper sub-lookups (18 diacritic classes -> [to_done[g], *marks])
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

    a_to_L_idx = {}
    for k in range(1, 10):
        a_to_L_idx[k] = len(lookups)
        lookups.append(make_single_lookup({A[i]: L[k][i] for i in range(36)}, flags=0))
    a_to_E_idx = len(lookups)
    lookups.append(make_single_lookup({A[i]: E[i] for i in range(36)}, flags=0))
    protect_done_idx = diac_lk_idx[""]

    space_glyphs = [g for g in ("space", "uni00A0") if g in gmap]
    sp_to_idx = {}
    for sp_g in SYN_SPACES:
        sp_to_idx[sp_g] = len(lookups)
        lookups.append(make_single_lookup({s: sp_g for s in space_glyphs}, flags=0))

    ccmp_main_indices = []

    # ------------------------------------------------------------------
    # PASS 0A & 0B: Word-start length tagging (@L1..@L9) & word-end (@E)
    # ------------------------------------------------------------------
    p0a_bt = {g: 1 for g in A + [x for k in range(1, 10) for x in L[k]]}
    p0a_inp = {g: 1 for g in A}
    p0a_la = {g: 1 for g in A}
    p0a_rules = {
        1: [
            ([1], [], [], []),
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

    p0b_rules = {1: [([], [], [1], []), ([], [], [], [(0, a_to_E_idx)])]}
    st_p0b = make_chain_fmt2_subtable(gmap, p0a_inp, {}, p0a_la, p0b_rules, A)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p0b], flags=IGNORE_MARKS))

    # ------------------------------------------------------------------
    # PASS 1: Protect letters already followed by a user-typed diacritic
    # ------------------------------------------------------------------
    p1_glyphs = list(to_done.keys())
    p1_inp = {g: 1 for g in p1_glyphs}
    p1_la = {m: 1 for m in USER_MARK_GLYPHS if m in gmap}
    p1_rules = {1: [([], [], [1], [(0, protect_done_idx)])]}
    st_p1 = make_chain_fmt2_subtable(gmap, p1_inp, {}, p1_la, p1_rules, p1_glyphs)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p1], flags=0))

    # ------------------------------------------------------------------
    # Shared class maps for Quran, Bigrams, and Lexicon
    # ------------------------------------------------------------------
    # Word input allows DL/DM/DE so partially user-vocalized words (e.g. بِسم, كُتِب)
    # STILL match Quran, Bigrams, and Lexicon while diac_lk_idx skips already-done letters!
    word_inp_cls = {}
    for i in range(36):
        word_inp_cls[A[i]] = 1 + i
        word_inp_cls[DM[i]] = 1 + i
        word_inp_cls[E[i]] = 37 + i
        word_inp_cls[DE[i]] = 37 + i
        word_inp_cls[L[1][i]] = 73 + i
        for k in range(2, 10):
            word_inp_cls[L[k][i]] = 73 + (k - 1) * 36 + i
            word_inp_cls[DL[k][i]] = 73 + (k - 1) * 36 + i
    lex_inp_cls = word_inp_cls

    def word_input_classes(w: str):
        n = len(w)
        lk = min(n, 9)
        cls0 = 73 + (lk - 1) * 36 + LETTER_TO_IDX[w[0]]
        if n == 1:
            return cls0, []
        tail = [1 + LETTER_TO_IDX[ch] for ch in w[1:-1]] + [37 + LETTER_TO_IDX[w[-1]]]
        return cls0, tail

    # Multi-word Backtrack / LookAhead class maps (invariant to done/not-done!)
    prev_bt_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for k in range(1, 10):
            prev_bt_cls[L[k][i]] = 2 + i
        for k in range(2, 10):
            prev_bt_cls[DL[k][i]] = 2 + i
        prev_bt_cls[DSE[i]] = 2 + i
        for g in (A[i], E[i], DM[i], DE[i]):
            prev_bt_cls[g] = 38 + i

    def prev_word_bt_classes(pw: str):
        res = [1]
        if len(pw) == 1:
            res.append(2 + LETTER_TO_IDX[pw[0]])
        else:
            for idx in range(len(pw) - 1, 0, -1):
                res.append(38 + LETTER_TO_IDX[pw[idx]])
            res.append(2 + LETTER_TO_IDX[pw[0]])
        return res

    def prev_words_bt_classes(words_tuple):
        # words_tuple is in logical order (w_{-k}, ..., w_{-1}); backtrack is reversed (closest first!)
        res = []
        for pw in reversed(words_tuple):
            res.extend(prev_word_bt_classes(pw))
        return res

    next_la_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for g in (E[i], L[1][i], DE[i], DSE[i]):
            next_la_cls[g] = 2 + i
        for k in range(2, 10):
            next_la_cls[L[k][i]] = 38 + i
            next_la_cls[DL[k][i]] = 38 + i
        for g in (A[i], DM[i]):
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

    def next_words_la_classes(words_tuple):
        res = []
        for nw in words_tuple:
            res.extend(next_word_la_classes(nw))
        return res

    # ------------------------------------------------------------------
    # PASS 2Q-1 / 2Q-2 / 2Q-3: Exact 6,236-Ayah Quran Engine [IgnoreMarks]
    # ------------------------------------------------------------------
    quran = model.get("quran")
    if quran:
        def emit_quran_tier(tier_name: str, items: list):
            if not items:
                return
            # Sort longest context first inside every bucket
            sorted_items = sorted(items, key=lambda kv: (-(len(kv[0][0]) + len(kv[0][2])), -len(kv[0][1]), kv[0]))
            buckets = defaultdict(list)
            for (bt_words, w, la_words), d in sorted_items:
                c0, tail = word_input_classes(w)
                bt = prev_words_bt_classes(bt_words) if bt_words else []
                la = next_words_la_classes(la_words) if la_words else []
                acts = [(pos, diac_lk_idx[d[pos]]) for pos in range(len(w))]
                buckets[c0].append((bt, tail, la, acts))
            sts = build_chunked_chain_subtables(gmap, word_inp_cls, prev_bt_cls, next_la_cls, buckets)
            ccmp_main_indices.append(len(lookups))
            lookups.append(wrap_extension_lookup(sts, flags=IGNORE_MARKS))
            max_bkt = max((len(v) for v in buckets.values()), default=0)
            print(f"  {tier_name:24s}: {len(items):6,} rules -> {len(sts):2d} subtables (max bucket={max_bkt})")

        emit_quran_tier("Pass 2Q-1 (Quran Long)", quran["q_long"])
        emit_quran_tier("Pass 2Q-2 (Quran 3-word)", quran["q_3w"])
        emit_quran_tier("Pass 2Q-3 (Quran 2-word)", quran["q_2w"])

    # ------------------------------------------------------------------
    # PASS 2A & 2B: Contextual Word Bigrams (MSA primary + Tashkeela OOV)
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
    print(f"  {'Pass 2A (Prev Bigrams)':24s}: {len(model['prev_bigrams']):6,} rules -> {len(st_p2a):2d} subtables")

    p2b_buckets = defaultdict(list)
    for w, nw, d in model["next_bigrams"]:
        c0, tail = word_input_classes(w)
        la = next_word_la_classes(nw)
        acts = [(pos, diac_lk_idx[d[pos]]) for pos in range(len(w))]
        p2b_buckets[c0].append(([], tail, la, acts))
    st_p2b = build_chunked_chain_subtables(gmap, word_inp_cls, {}, next_la_cls, p2b_buckets)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(st_p2b, flags=IGNORE_MARKS))
    print(f"  {'Pass 2B (Next Bigrams)':24s}: {len(model['next_bigrams']):6,} rules -> {len(st_p2b):2d} subtables")

    # ------------------------------------------------------------------
    # PASS 2Q-4: Standalone 1-word Quran ayat (28 ayat, runs AFTER bigrams!)
    # ------------------------------------------------------------------
    if quran and quran["q_1w"]:
        q1_buckets = defaultdict(list)
        for w, d in sorted(quran["q_1w"].items(), key=lambda kv: (-len(kv[0]), kv[0])):
            c0, tail = word_input_classes(w)
            acts = [(pos, diac_lk_idx[d[pos]]) for pos in range(len(w))]
            q1_buckets[c0].append(([], tail, [], acts))
        st_q1 = build_chunked_chain_subtables(gmap, word_inp_cls, {}, {}, q1_buckets)
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup(st_q1, flags=IGNORE_MARKS))
        print(f"  {'Pass 2Q-4 (Quran 1w)':24s}: {len(quran['q_1w']):6,} rules -> {len(st_q1):2d} subtables")

    # ------------------------------------------------------------------
    # PASS 2S: General Arabic Syntactic Case Rules (~180 rules, ~4 KB!)
    #   Step 2S-A: Tag space following PREPS / ACC / AN / SUBJ / JUSS
    #   Step 2S-B: Apply word-final case ending to untagged E[ch] (preserving stem for Pass 3/4!)
    # ------------------------------------------------------------------
    sp_tag_inp = {g: 1 for g in space_glyphs}
    sp_tag_rules = {1: []}
    # Backtrack for a space directly after particle word w: [w[-1], ..., w[0]] (NO leading space class!)
    def particle_bt(pw: str):
        if len(pw) == 1:
            return [2 + LETTER_TO_IDX[pw[0]]]
        return [38 + LETTER_TO_IDX[pw[idx]] for idx in range(len(pw) - 1, 0, -1)] + [2 + LETTER_TO_IDX[pw[0]]]

    for words, sp_g in (
        (SYN_PREPS, SP_PREP),
        (SYN_ACC, SP_ACC),
        (SYN_AN, SP_AN),
        (SYN_SUBJ, SP_SUBJ),
        (SYN_JUSS, SP_JUSS),
    ):
        for pw in sorted(words, key=lambda s: (-len(s), s)):
            sp_tag_rules[1].append((particle_bt(pw), [], [], [(0, sp_to_idx[sp_g])]))
    st_2sa = make_chain_fmt2_subtable(gmap, sp_tag_inp, prev_bt_cls, {}, sp_tag_rules, space_glyphs)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_2sa], flags=IGNORE_MARKS))

    # Step 2S-B: Match untagged word-end E[ch] via Format 3 Coverage rules (independent coverage per position!)
    all_mid = [A[i] for i in range(36)] + [DM[i] for i in range(36)]
    e_decl_no_ta_nun = [E[i] for i, c in enumerate(ARABIC_LETTERS) if c not in DECL_BAD_END and c not in ("ة", "ن")]
    e_ta = [E[LETTER_TO_IDX["ة"]]]
    e_nun = [E[LETTER_TO_IDX["ن"]]]
    mid_ywa = [A[LETTER_TO_IDX[c]] for c in "يوا"] + [DM[LETTER_TO_IDX[c]] for c in "يوا"]

    def make_chain_fmt3_subtable(bt_covs: list, inp_covs: list, la_covs: list, actions: list):
        st = ot.ChainContextSubst()
        st.Format = 3
        st.BacktrackCoverage = [buildCoverage(sorted(set(c), key=gmap.__getitem__), gmap) for c in bt_covs]
        st.BacktrackGlyphCount = len(st.BacktrackCoverage)
        st.InputCoverage = [buildCoverage(sorted(set(c), key=gmap.__getitem__), gmap) for c in inp_covs]
        st.InputGlyphCount = len(st.InputCoverage)
        st.LookAheadCoverage = [buildCoverage(sorted(set(c), key=gmap.__getitem__), gmap) for c in la_covs]
        st.LookAheadGlyphCount = len(st.LookAheadCoverage)
        recs = []
        for seq_idx, lk_idx in sorted(actions, reverse=True):
            rec = ot.SubstLookupRecord()
            rec.SequenceIndex = seq_idx
            rec.LookupListIndex = lk_idx
            recs.append(rec)
        st.SubstLookupRecord = recs
        st.SubstCount = len(recs)
        return st

    cov_any_mid = all_mid
    cov_mid_not_ywa = [g for g in all_mid if g not in set(mid_ywa)]
    cov_mid_lam = [A[LETTER_TO_IDX["ل"]], DM[LETTER_TO_IDX["ل"]]]
    cov_mid_non_lam = [g for g in all_mid if g not in set(cov_mid_lam)]
    cov_mid_alif = [A[LETTER_TO_IDX["ا"]], DM[LETTER_TO_IDX["ا"]]]
    cov_mid_bk = [A[LETTER_TO_IDX[c]] for c in "بك"] + [DM[LETTER_TO_IDX[c]] for c in "بك"]
    cov_st_alif = [L[k][LETTER_TO_IDX["ا"]] for k in range(2, 10)] + [DL[k][LETTER_TO_IDX["ا"]] for k in range(2, 10)]
    cov_st_lam = [L[k][LETTER_TO_IDX["ل"]] for k in range(2, 10)] + [DL[k][LETTER_TO_IDX["ل"]] for k in range(2, 10)]
    cov_st_bk = [L[k][LETTER_TO_IDX[c]] for c in "بك" for k in range(2, 10)] + [DL[k][LETTER_TO_IDX[c]] for c in "بك" for k in range(2, 10)]
    cov_st_wf = [L[k][LETTER_TO_IDX[c]] for c in "وف" for k in range(2, 10)] + [DL[k][LETTER_TO_IDX[c]] for c in "وف" for k in range(2, 10)]
    cov_st_non_alif = [L[k][i] for i, c in enumerate(ARABIC_LETTERS) if c != "ا" for k in range(2, 10)] + [
        DL[k][i] for i, c in enumerate(ARABIC_LETTERS) if c != "ا" for k in range(2, 10)
    ]
    cov_st_verb = [L[k][LETTER_TO_IDX[c]] for c in "يتنأ" for k in range(2, 10)] + [DL[k][LETTER_TO_IDX[c]] for c in "يتنأ" for k in range(2, 10)]
    cov_e_noun = e_decl_no_ta_nun + e_ta
    cov_e_verb = e_decl_no_ta_nun
    cov_e_all_decl = e_decl_no_ta_nun + e_ta + e_nun
    cov_any_space = space_glyphs + SYN_SPACES

    # Helper: for a given word-prefix backtrack sequence (closest-to-word-start first, ending at optional SP_*),
    # emit Format 3 rules for total word lengths min_len..12 matching E[noun/verb] (excluding -ين/-ون/-ان on E['ن']!)
    syn_fmt3_subtables = []

    def add_syn_family(prefix_bt_tail: list, min_len: int, target_diac: str, allow_ta: bool, la_covs: list = None):
        """prefix_bt_tail: list of coverages from the last prefix letter backward to word-start (and optional SP_*).
        Example for `SP_PREP + الـ`: prefix_bt_tail = [cov_mid_lam, cov_st_alif, [SP_PREP]] (prefix len = 2 letters).
        """
        la_covs = la_covs or []
        lk_idx = diac_lk_idx[target_diac]
        # Count how many letters of the word are already in prefix_bt_tail (exclude trailing SP_*!)
        pfx_letters = sum(1 for c in prefix_bt_tail if not set(c).issubset(set(SYN_SPACES)))
        e_main = cov_e_noun if allow_ta else cov_e_verb
        for wlen in range(min_len, 13):
            mid_cnt = wlen - pfx_letters - 1  # letters between prefix and E
            if mid_cnt < 0:
                continue
            # 1) Non-nun endings: any mid_cnt letters
            bt1 = [cov_any_mid] * mid_cnt + prefix_bt_tail
            syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt1, [e_main], la_covs, [(0, lk_idx)]))
            # 2) E['ن'] ending: immediately preceding letter must NOT be in {ي, و, ا}!
            if mid_cnt >= 1:
                bt2 = [cov_mid_not_ywa] + [cov_any_mid] * (mid_cnt - 1) + prefix_bt_tail
                syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt2, [e_nun], la_covs, [(0, lk_idx)]))
            else:
                # Immediately preceded by last prefix letter — allow only if that prefix isn't {ي,و,ا}
                if not set(prefix_bt_tail[0]).intersection(set(mid_ywa)):
                    syn_fmt3_subtables.append(make_chain_fmt3_subtable(prefix_bt_tail, [e_nun], la_covs, [(0, lk_idx)]))

    # Family 1: PREP + الـ[decl] -> kasra
    add_syn_family([cov_mid_lam, cov_st_alif, [SP_PREP]], min_len=4, target_diac="\u0650", allow_ta=True)
    # Family 2: Attached بالـ / كالـ / للـ (+ و/ف) -> kasra
    add_syn_family([cov_mid_lam, cov_mid_alif, cov_st_bk], min_len=5, target_diac="\u0650", allow_ta=True)
    add_syn_family([cov_mid_lam, cov_st_lam], min_len=5, target_diac="\u0650", allow_ta=True)
    add_syn_family([cov_mid_lam, cov_mid_alif, cov_mid_bk, cov_st_wf], min_len=6, target_diac="\u0650", allow_ta=True)
    add_syn_family([cov_mid_lam, cov_mid_lam, cov_st_wf], min_len=6, target_diac="\u0650", allow_ta=True)
    # Family 3: Idafa head: PREP + non-ال[decl] + space + الـ -> kasra (including ا + non-ل like ابتغاء/استخدام!)
    add_syn_family([cov_st_non_alif, [SP_PREP]], min_len=3, target_diac="\u0650", allow_ta=True, la_covs=[cov_any_space, cov_st_alif, cov_mid_lam])
    add_syn_family([cov_mid_non_lam, cov_st_alif, [SP_PREP]], min_len=3, target_diac="\u0650", allow_ta=True, la_covs=[cov_any_space, cov_st_alif, cov_mid_lam])
    # Family 4: إن / أن / لكن / لعل / ليت + الـ[decl] -> fatha
    add_syn_family([cov_mid_lam, cov_st_alif, [SP_ACC, SP_AN]], min_len=4, target_diac="\u064e", allow_ta=True)
    # Family 5: أن / لن / كي / لكي + [يتنأ]verb (len>=4) -> fatha
    add_syn_family([cov_st_verb, [SP_SUBJ, SP_AN]], min_len=4, target_diac="\u064e", allow_ta=False)
    # Family 6: لم / ولم / فلم + [يتنأ]verb -> kasra before الـ, sukun otherwise
    add_syn_family([cov_st_verb, [SP_JUSS]], min_len=3, target_diac="\u0650", allow_ta=False, la_covs=[cov_any_space, cov_st_alif, cov_mid_lam])
    add_syn_family([cov_st_verb, [SP_JUSS]], min_len=3, target_diac="\u0652", allow_ta=False)

    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(syn_fmt3_subtables, flags=IGNORE_MARKS))
    print(f"  {'Pass 2S (Syntax Case)':24s}: {len(syn_fmt3_subtables):6,} rules (Format 3) + {len(sp_tag_rules[1])} space tags")

    # ------------------------------------------------------------------
    # PASS 3: Pruned Word Lexicon (preserves Pass 2S & user-typed final marks!)
    # ------------------------------------------------------------------
    p3_buckets = defaultdict(list)
    for w, (full_d, diffs) in sorted(model["pruned_lex"].items(), key=lambda kv: (-len(kv[0]), kv[0])):
        c0, tail = word_input_classes(w)
        acts = [(pos, diac_lk_idx[diac]) for pos, diac in diffs]
        p3_buckets[c0].append(([], tail, [], acts))
    st_p3 = build_chunked_chain_subtables(gmap, lex_inp_cls, {}, {}, p3_buckets)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(st_p3, flags=IGNORE_MARKS))
    print(f"  {'Pass 3  (Pruned Lex)':24s}: {len(model['pruned_lex']):6,} rules -> {len(st_p3):2d} subtables")

    # ------------------------------------------------------------------
    # PASS 4: Pruned Character N-gram Backoff Cascade [IgnoreMarks]
    # ------------------------------------------------------------------
    ng_inp_cls = {}
    ng_ctx_cls = {}
    for i in range(36):
        ng_inp_cls[A[i]] = 1 + i
        ng_ctx_cls[A[i]] = 1 + i
        ng_ctx_cls[DM[i]] = 1 + i
        for k in range(2, 10):
            ng_inp_cls[L[k][i]] = 37 + i
            ng_ctx_cls[L[k][i]] = 37 + i
            ng_ctx_cls[DL[k][i]] = 37 + i
        ng_inp_cls[E[i]] = 73 + i
        ng_ctx_cls[E[i]] = 73 + i
        ng_ctx_cls[DE[i]] = 73 + i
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

    ng_order = [
        ("5C", 2), ("4R", 1), ("4L", 2), ("3C", 1), ("3R", 0), ("3L", 2), ("2R", 0), ("2L", 1),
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
            bt = [tok_to_ng_cls(key[j]) for j in range(tpos - 1, -1, -1)]
            la = [tok_to_ng_cls(key[j]) for j in range(tpos + 1, len(key))]
            buckets[c0].append((bt, [], la, [(0, diac_lk_idx[diac])]))
        sts = build_chunked_chain_subtables(gmap, ng_inp_cls, ng_ctx_cls, ng_ctx_cls, buckets)
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup(sts, flags=IGNORE_MARKS))
        tot_ng_st += len(sts)

    lvl1_map = {}
    for g, cid in ng_inp_cls.items():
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
    print(f"  {'Pass 4  (CharNG)':24s}: {sum(len(v) for v in char_tables.values()):6,} rules -> {tot_ng_st + 1:2d} subtables")

    # ------------------------------------------------------------------
    # PASS 5: Cleanup — revert all temporary glyphs & syntactic spaces
    # ------------------------------------------------------------------
    cleanup_map = {}
    for i in range(36):
        for g in (E[i], DM[i], DE[i], DSE[i]):
            cleanup_map[g] = A[i]
        for k in range(1, 10):
            cleanup_map[L[k][i]] = A[i]
        for k in range(2, 10):
            cleanup_map[DL[k][i]] = A[i]
    for sp_g in SYN_SPACES:
        cleanup_map[sp_g] = "space"
    ccmp_main_indices.append(len(lookups))
    lookups.append(make_single_lookup(cleanup_map, flags=0))

    # Prepend our lookups to Kitab's GSUB table
    gsub = font["GSUB"].table
    offset = len(lookups)
    shift_gsub_lookups(gsub, offset)
    gsub.LookupList.Lookup = lookups + gsub.LookupList.Lookup

    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "ccmp":
            fr.Feature.LookupListIndex = ccmp_main_indices + fr.Feature.LookupListIndex

    # ------------------------------------------------------------------
    # Stylistic Sets (after rlig & calt):
    #   ss01: Internal Vowels Only (keeps shadda & dagger alif, strips case endings)
    #   ss02: Hide ALL harakat including dagger alif (preserving hamza on أ/إ)
    # ------------------------------------------------------------------
    all_kitab_marks = [
        g for g in (
            "uni064B", "uni064C", "uni064D", "uni064D.lowered", "uni064E", "uni064F",
            "uni0650", "uni0650.lowered", "uni0651", "uni0652",
            "uni0651064B", "uni0651064C", "uni0651064D", "uni0651064E", "uni0651064F", "uni06510650",
            "uni0654064E", "uni0654064F",
            "uni0670", "uni0670.large", "uni0670.isol", "uni0670.lellah", "uni06510670",
        )
        if g in gmap
    ]
    gdef_classes = font["GDEF"].table.GlyphClassDef.classDefs
    all_kitab_arabic_bases = [
        g for g in order
        if g.startswith("uni06") and gdef_classes.get(g, 1) in (1, 2) and g not in all_kitab_marks
        and not g.endswith((".E", ".DM", ".DE", ".DSE"))
        and not re.search(r"\.D?L\d$", g)
    ]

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

    ss01_inp = {g: 1 for g in ss01_strip_map}
    ss01_la = {g: 1 for g in all_kitab_arabic_bases}
    for m in all_kitab_marks + ["uni0654", "uni0655", "uni0653.small"]:
        if m in gmap and m not in ss01_la:
            ss01_la[m] = 2
    ss01_rules = {
        1: [
            ([], [], [1], []),
            ([], [], [2, 1], []),
            ([], [], [2, 2, 1], []),  # handles shadda+fatha+dagger_alif inside a word!
            ([], [], [], [(0, ss01_sub_idx)]),
        ]
    }
    st_ss01 = make_chain_fmt2_subtable(gmap, ss01_inp, {}, ss01_la, ss01_rules, list(ss01_strip_map.keys()))
    ss01_main_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(wrap_extension_lookup([st_ss01], flags=0))

    ss02_map = {g: BLANK_MARK for g in all_kitab_marks if not g.startswith("uni0654")}
    for g in ("uni0654064E", "uni0654064F"):
        if g in gmap:
            ss02_map[g] = "uni0654"
    ss02_main_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(make_single_lookup(ss02_map, flags=0))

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

    add_colr_palettes(font)
    set_font_metadata(font, "Tashkeel Kitab")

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
    ap.add_argument("--train", type=Path, default=Path("data/msa5m_train.txt"))
    ap.add_argument("--tash-backoff", type=Path, default=Path("../tashkeel-font/data/train.txt"))
    ap.add_argument("--quran", type=Path, default=Path("data/quran_imlaei_6236.tsv"))
    ap.add_argument("--base-font", type=Path, default=Path("base/Kitab-Regular.woff2"))
    ap.add_argument("--out-ttf", type=Path, default=Path("dist/TashkeelKitab.ttf"))
    ap.add_argument("--out-woff2", type=Path, default=Path("dist/TashkeelKitab.woff2"))
    ap.add_argument("--lex-k", type=int, default=180000)
    ap.add_argument("--backoff-lex-k", type=int, default=25000)
    ap.add_argument("--prev-bi", type=int, default=35000)
    ap.add_argument("--next-bi", type=int, default=22000)
    ap.add_argument("--backoff-prev-bi", type=int, default=4000)
    ap.add_argument("--backoff-next-bi", type=int, default=2000)
    ap.add_argument("--char-min-gain", type=int, default=4)
    ap.add_argument("--char-tiebreak", action=argparse.BooleanOptionalAction, default=True,
                    help="Break lexicon frequency ties using character n-gram predictions (default: on)")
    ap.add_argument("--cache", type=Path, default=Path("data/model_cache_5m.pkl"))
    ap.add_argument("--retrain", action="store_true")
    args = ap.parse_args()

    cache_key = (
        "v2_5m", str(args.train), str(args.tash_backoff), str(args.quran),
        args.lex_k, args.backoff_lex_k, args.prev_bi, args.next_bi,
        args.backoff_prev_bi, args.backoff_next_bi, args.char_min_gain,
    )
    if args.char_tiebreak:
        cache_key += ("char_tiebreak",)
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
            tash_train_path=args.tash_backoff,
            quran_tsv=args.quran,
            lex_top_k=args.lex_k,
            backoff_lex_k=args.backoff_lex_k,
            max_prev_bi=args.prev_bi,
            max_next_bi=args.next_bi,
            backoff_prev_bi=args.backoff_prev_bi,
            backoff_next_bi=args.backoff_next_bi,
            char_min_gain=args.char_min_gain,
            char_tiebreak=args.char_tiebreak,
        )
        args.cache.parent.mkdir(parents=True, exist_ok=True)
        with args.cache.open("wb") as f:
            pickle.dump({"key": cache_key, "model": model}, f)
    compile_font(args.base_font, model, args.out_ttf, args.out_woff2)


if __name__ == "__main__":
    main()
