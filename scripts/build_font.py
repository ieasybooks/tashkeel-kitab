#!/usr/bin/env python3
"""Train and compile TashkeelKitab v2: unified pure-OpenType MSA + 100% Exact Quran font.

Pipeline compiled into GSUB (prepended to ccmp, before base font's hamza/joining/rlig):
  Pass 0:    Hide tatweel (U+0640) & waqf spacing as temporary marks; tag word starts (@L1..@L{max}) & ends (@E) [IgnoreMarks]
  Pass 1:    Protect vocalized letters (@D_*), pre-lock Alif Wasla (U+0671) & carrier-alif tanwin (Xاً/لاَ),
             and tag standalone shadda so missing vowels are still placed [flags=0]
  Pass 2Q-1: Quran Long & Exception overrides (4+ words & shared-phrase disambiguators) [IgnoreMarks]
  Pass 2Q-2: Quran 3-word exact differential overrides (100% of 6,236 ayat) [IgnoreMarks]
  Pass 2Q-3: Quran 2-word ayat exact overrides [IgnoreMarks]
  Pass 2A:   MSA + OOV + Quran-fragment prev-word bigrams (prev_word + space + word) [IgnoreMarks]
  Pass 2B:   MSA + OOV + Quran-fragment next-word bigrams (word + space + next_word) [IgnoreMarks]
  Pass 2Q-4: Quran 1-word ayat overrides (28 standalone ayat, after bigrams) [IgnoreMarks]
  Pass 2S:   General Arabic syntactic case rules (mabni/pronoun guards, pre-الـ sandhi, diptotes,
             geminate/nisba final-shadda preservation, sound fem plural, prepositions, idafa, إن/أن/لن/كي/لم) [IgnoreMarks]
  Pass 3:    Pruned word lexicon (MSA primary + Tashkeela OOV backoff; preserves Pass 2S/user final marks) [IgnoreMarks]
  Pass 4:    Pruned character n-gram backoff cascade (5C -> 4R -> 4L -> 3C -> 3R -> 3L -> 2R -> 2L -> 1) [IgnoreMarks]
  Pass 5:    Reconcile standalone shadda & duplicate marks; revert all temporary glyphs/spaces/tatweel/waqf [flags=0]
  ... followed by base font's untouched ccmp -> init/medi/fina -> rlig -> calt -> GPOS mark/mkmk/curs/kern!

Additional OpenType user controls (appended after rlig/calt):
  - ss01: Internal vowels only (hides word-final case endings before spaces, punctuation & digits; keeps shadda & dagger alif)
  - ss02: Raw mode (hides all harakat including dagger alif, preserving hamzas)
  - COLR/CPAL: Two-tone hamza(foreground ink)/vowel(tint) + 5 palettes (Blue, Black, White, Amber, Emerald)
"""
from __future__ import annotations

import argparse
import array
import copy
import gc
import pickle
import re
import time
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

from fontTools.colorLib.builder import buildCOLR, buildCPAL
from fontTools.otlLib.builder import buildCoverage, buildLookup
from fontTools.ttLib import TTFont, woff2
from fontTools.ttLib.tables import otTables as ot
from fontTools.ttLib.tables import ttProgram
from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphCoordinates

FONT_VERSION = "2.100"

ARABIC_LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهوىيءآأؤإئة"
assert len(ARABIC_LETTERS) == 36 and len(set(ARABIC_LETTERS)) == 36
ARABIC_SET = set(ARABIC_LETTERS)
LETTER_TO_IDX = {ch: i for i, ch in enumerate(ARABIC_LETTERS)}

# Aliased Unicode letters sharing canonical GSUB classes during Passes 0-4 (zero extra rules!)
# and restored to their own nominal glyphs in Pass 5.
LETTER_ALIASES: dict[str, str] = {
    "\u0671": "\u0627",  # ٱ Alif Wasla -> ا
    "\u06CC": "\u064A",  # ی Farsi Yeh  -> ي
    "\u06A9": "\u0643",  # ک Keheh      -> ك
}
# Aliases pre-locked in Pass 1 so they participate in word matching without receiving a colliding vowel
PRELOCK_ALIASES: set[str] = {"\u0671"}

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
# Marks that lock a letter as already vocalized (excludes standalone shadda uni0651)
USER_VOWEL_MARK_GLYPHS = [
    "uni064B", "uni064C", "uni064D", "uni064E", "uni064F",
    "uni0650", "uni0652", "uni0670",
]
SHADDA_COMPAT_VOWEL_GLYPHS = [
    "uni064B", "uni064C", "uni064D", "uni064E", "uni064F",
    "uni0650", "uni0670",
]
WAQF_COMBINING_GLYPHS = (
    "uni06D6", "uni06D7", "uni06D8", "uni06D9", "uni06DA", "uni06DB", "uni06DC",
)
WAQF_SYMBOL_REMAP = {
    "uni06DE": "tashkeel.waqf_de",  # ۞ Rub el Hizb
    "uni06E9": "tashkeel.waqf_e9",  # ۩ Place of Sajdah
}
IGNORE_MARKS = 0x0008
FOREGROUND_COLOR_INDEX = 0xFFFF  # OpenType COLR v0 special index for foreground text ink

# General syntactic case particle sets (verified high precision across MSA & Classical Arabic)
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
IDAFA_BAD_END = set("اىيآوهك")
VERB_BAD_END = set("اىيآوةهك")

# Tier 0: Indeclinable (mabni) & false-positive words protected from Pass 2S case overwrites
SYN_SKIP_WORDS = frozenset({
    "الآن", "هذا", "هذه", "ذلك", "تلك", "هؤلاء", "أولئك",
    "الذي", "التي", "الذين", "اللاتي", "اللواتي", "اللائي",
    "اللذان", "اللتان", "اللذين", "اللتين",
    "حيث", "أمس", "هنا", "هناك", "هنالك", "ثمة", "كيف", "أين", "أينما",
    "متى", "أيان", "أنى", "كم", "لدى", "لدن", "إذا", "لما",
    "نحن", "أنت", "أنتما", "أنتن", "كان", "ليس",
    "أبو", "أبي", "أبا", "أخو", "أخي", "أخا", "ذو", "ذي", "ذا", "فو", "في", "فا",
    "بالغ", "بالغة", "بالغت", "بالغوا", "بالغين", "بالغون", "بالكم", "بالم",
    "كالح", "كالحة", "كالئ", "كالوا", "للك", "للهم", "للذين", "للاتي", "للواتي",
    "بالذي", "بالتي", "بالذين", "باللاتي", "باللواتي", "كالذي", "كالتي", "كالذين",
    "وبالذي", "وبالتي", "وبالذين", "وللذين", "فللذين",
    "تصل", "يصل", "نصلي", "تصلي", "يصلي",
    "يشتد", "تشتد", "يستعد", "تستعد", "يمتد", "تمتد", "يختص", "تختص",
    "يهتم", "تهتم", "يستمر", "تستمر", "يستقل", "تستقل", "يعتد", "تعتد",
    "يضطر", "تضطر", "يصح", "تصح", "يحل", "تحل", "يدل", "تدل",
    "يتم", "تتم", "يعم", "تعم", "يخص", "تخص", "يحب", "تحب", "يظن", "تظن",
    "يشك", "تشك", "يمر", "تمر", "يفر", "تفر", "يقر", "تقر", "يجر", "تجر",
    "يضر", "تضر", "يسر", "تسر", "يرد", "ترد", "يمد", "تمد", "يشد", "تشد",
    "يسد", "تسد", "يحد", "تحد", "يصد", "تصد", "ينفك", "تنفك", "يرتد", "ترتد",
    "ينحل", "تنحل", "ينضم", "تنضم", "يمتن", "تمتن", "يعتز", "تعتز",
    "يشتق", "تشتق", "يستحق", "تستحق", "يستحب", "تستحب", "يستدل", "تستدل",
    "يستمد", "تستمد", "يحتج", "تحتج", "يحتل", "تحتل", "ينصب", "تنصب",
    "فهم",
})

# Broken plurals / singulars ending in -ات that take fatha (not sound fem plural kasra) after إن/أن
SYN_BROKEN_AT_AL = frozenset({
    "الأوقات", "الأصوات", "الأموات", "الأقوات", "الأبيات", "الأشتات",
    "النبات", "الثبات", "الممات", "الفرات", "الشتات", "الفوات",
    "الميقات", "السكات", "الرفات", "السبات",
})

# Pre-الـ consonant-cluster resolution (التقاء الساكنين) before space + الـ (len >= 3)
SYN_ILTIQA_BEFORE_AL = {
    "من": "\u064e", "ومن": "\u064e", "فمن": "\u064e",
    "عن": "\u0650", "وعن": "\u0650", "فعن": "\u0650",
    "أو": "\u0650", "بل": "\u0650", "هل": "\u0650", "إذ": "\u0650",
    "لم": "\u0650", "ولم": "\u0650", "فلم": "\u0650",
    "مذ": "\u0650", "قد": "\u0650", "وقد": "\u0650", "فقد": "\u0650",
    "قالت": "\u0650", "وقالت": "\u0650", "فقالت": "\u0650",
    "كانت": "\u0650", "وكانت": "\u0650", "فكانت": "\u0650",
    "ليست": "\u0650", "وليست": "\u0650",
    "صارت": "\u0650", "وصارت": "\u0650",
    "أصبحت": "\u0650", "وأصبحت": "\u0650",
    "جاءت": "\u0650", "وجاءت": "\u0650", "فجاءت": "\u0650",
    "هم": "\u064f", "وهم": "\u064f", "أنتم": "\u064f", "وأنتم": "\u064f",
    "كنتم": "\u064f", "وكنتم": "\u064f",
    "عليهم": "\u064f", "وعليهم": "\u064f", "فعليهم": "\u064f",
    "فيهم": "\u064f", "وفيهم": "\u064f", "إليهم": "\u064f", "وإليهم": "\u064f",
    "منهم": "\u064f", "ومنهم": "\u064f", "عنهم": "\u064f", "وعنهم": "\u064f",
    "بهم": "\u064f", "وبهم": "\u064f", "لهم": "\u064f", "ولهم": "\u064f", "فلهم": "\u064f",
    "معهم": "\u064f", "عندهم": "\u064f", "بينهم": "\u064f",
    "عليكم": "\u064f", "وعليكم": "\u064f", "فعليكم": "\u064f",
    "فيكم": "\u064f", "وفيكم": "\u064f", "إليكم": "\u064f", "وإليكم": "\u064f",
    "منكم": "\u064f", "ومنكم": "\u064f", "عنكم": "\u064f", "وعنكم": "\u064f",
    "بكم": "\u064f", "وبكم": "\u064f", "لكم": "\u064f", "ولكم": "\u064f", "فلكم": "\u064f",
}

# Diptote proper names (الممنوع من الصرف): take fatha (not kasra) after prepositions
SYN_DIPTOTE_NAMES = frozenset({
    "إبراهيم", "إسماعيل", "أحمد", "عائشة", "عثمان", "سليمان", "يوسف", "داود",
    "يعقوب", "إسحاق", "مريم", "فاطمة", "خديجة", "زينب", "معاوية", "طلحة", "حمزة", "يزيد",
    "مروان", "سفيان", "نعمان", "فرعون", "جبريل", "إبليس", "ميكائيل", "هارون", "قارون",
    "لقمان", "يونس", "أيوب", "إدريس", "إلياس", "عمران", "صفوان", "آدم", "إسرائيل",
    "قتادة", "أسامة", "عكرمة", "ربيعة", "عبيدة", "حذيفة", "حفصة", "آمنة", "رمضان", "شعبان",
    "مكة", "بغداد", "دمشق", "مصر", "جهنم", "يثرب", "خيبر", "فلسطين", "خراسان",
})

# High-frequency final-shadda geminate & nisba stems (emit ّ+case instead of stripping final shadda!)
_FINAL_SHADDA_STEMS = frozenset({
    "حق", "شر", "بر", "حر", "حج", "جد", "رد", "حد", "صد", "مد", "عد", "شد", "سد", "بد",
    "ود", "نص", "خص", "قص", "حس", "مس", "شك", "فك", "سر", "ضر", "ظن", "سن", "فن",
    "جن", "كل", "جل", "ظل", "ذل", "غل", "رب", "حب", "لب", "سب", "طب", "هم", "غم", "ذم",
    "ضم", "سم", "عم", "أم", "خط", "حط", "شط", "قط", "كف", "صف", "دف", "خف", "رف", "ضد",
    "غش", "بث", "حث", "عز", "لج", "شح", "رق", "دق", "شق",
    "مقر", "محل", "ممر", "مفر", "مضر", "مهم", "متم", "ملف", "محك", "مضطر", "مختص", "مهتم",
    "ممتد", "مشتد", "مستقر", "مستمر", "مستقل", "معتد", "محتل", "منحل", "منضم", "مستحق", "مستعد",
    "أصح", "أقل", "أهم", "أتم", "أشد", "أحق", "أحب", "أدل", "أعم", "أخص", "أعز", "أبر",
    "خاص", "تام", "ضال", "حاج", "جاد", "حاد", "شاب", "ضار", "حار",
    "دواب", "خواص", "حواس", "مواد", "شواذ", "مهام", "مضار", "عدو", "علو", "غلو", "سمو", "نمو", "دنو",
    "نبي", "عربي", "شرعي", "نبوي", "لغوي", "نحوي", "إسلامي", "إنساني", "رباني", "روحاني",
    "قوي", "غني", "علي", "ولي", "صبي", "ذكي", "زكي", "تقي", "نقي", "بري", "سوي", "حي", "كرسي",
    "أصلي", "فرعي", "كلي", "جزئي", "حقيقي", "مجازي", "ذاتي", "جوهري", "ضروري", "نظري", "عملي",
    "علمي", "أدبي", "شعري", "تاريخي", "ديني", "دنيوي", "أبدي", "أزلي", "طبيعي", "صناعي", "زراعي",
    "تجاري", "سياسي", "اجتماعي", "اقتصادي", "قانوني", "رسمي", "شخصي", "يومي", "شهري", "سنوي",
    "دولي", "وطني", "عالمي", "محلي", "مركزي", "أساسي", "رئيسي", "أولي", "ثانوي", "ابتدائي",
    "عسكري", "بحري", "جوي", "أرضي", "سماوي", "مادي", "بشري", "إلهي", "قدسي", "نفسي", "بدني",
    "شافعي", "حنفي", "مالكي", "حنبلي", "بخاري", "زهري", "تابعي", "فقهي", "أصولي", "عقلي", "نقلي",
})
_ATT_PREP_PFXS = ("بال", "كال", "لل", "وبال", "وكال", "ولل", "فبال", "فكال", "فلل")
SYN_FINAL_SHADDA_AL = frozenset("ال" + st for st in _FINAL_SHADDA_STEMS if 4 <= len(st) + 2 <= 12)
SYN_FINAL_SHADDA_ATT = frozenset(
    pfx + st for st in _FINAL_SHADDA_STEMS for pfx in _ATT_PREP_PFXS if len(pfx) + 2 <= len(pfx) + len(st) <= 12
)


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
    for pfx in _ATT_PREP_PFXS:
        if u.startswith(pfx) and len(pfx) + 2 <= len(u) <= 12:
            return u[-1] not in DECL_BAD_END and not u.endswith(("ين", "ون", "ان"))
    return False


def is_decl_idafa_head(u: str) -> bool:
    return (
        not u.startswith("ال")
        and 3 <= len(u) <= 12
        and u[-1] not in IDAFA_BAD_END
        and not u.endswith(("ين", "ون", "ان", "هن", "كن", "هم", "كم", "تم"))
    )


def is_impf_verb(u: str, min_len: int = 3) -> bool:
    return (
        min_len <= len(u) <= 12
        and u[0] in "يتنأ"
        and not u.startswith("ال")
        and u[-1] not in VERB_BAD_END
        and not u.endswith(("ين", "ون", "ان", "هم", "كم", "تم"))
    )


def _next_is_al(next_u: str | None) -> bool:
    return bool(next_u and len(next_u) >= 3 and next_u.startswith("ال"))


def predict_syntax_last(prev_u: str | None, u: str, next_u: str | None) -> str | None:
    """Exact mirror of Pass 2S general syntactic case rules (returns final-letter override or None)."""
    if not u or len(u) > 12:
        return None
    if u in SYN_SKIP_WORDS:
        return None
    if _next_is_al(next_u) and u in SYN_ILTIQA_BEFORE_AL:
        return SYN_ILTIQA_BEFORE_AL[u]
    if prev_u in SYN_PREPS_SET and u in SYN_DIPTOTE_NAMES:
        return "\u064e"
    if u in SYN_FINAL_SHADDA_AL:
        if prev_u in SYN_PREPS_SET:
            return "\u0651\u0650"
        if prev_u in SYN_ACC_SET:
            return "\u0651\u064e"
        return None
    if u in SYN_FINAL_SHADDA_ATT:
        return "\u0651\u0650"
    if prev_u in SYN_PREPS_SET and is_decl_al(u):
        return "\u0650"
    if is_attached_prep_al(u):
        return "\u0650"
    if prev_u in SYN_PREPS_SET and is_decl_idafa_head(u) and _next_is_al(next_u):
        return "\u0650"
    if prev_u in SYN_ACC_SET and u.startswith("ال") and 6 <= len(u) <= 12 and u.endswith("ات") and u not in SYN_BROKEN_AT_AL:
        return "\u0650"
    if prev_u in SYN_ACC_SET and is_decl_al(u):
        return "\u064e"
    if prev_u in SYN_SUBJ_SET and is_impf_verb(u, min_len=4):
        return "\u064e"
    if prev_u in SYN_JUSS_SET and is_impf_verb(u, min_len=3):
        return "\u0650" if _next_is_al(next_u) else "\u0652"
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
        line = line.rstrip("\n")
        if not line:
            continue
        s, a, txt = line.split("\t")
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

    q_long = {}   # (bt_tuple, u, la_tuple) -> gold_d
    q_3w = {}     # (bt_tuple, u, la_tuple) -> gold_d
    q_2w = {}     # (bt_tuple, u, la_tuple) -> gold_d
    q_1w = {}     # u -> gold_d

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

    def add_exception_for_span(bt_span, target_u, la_span, default_d, lower_tier_name):
        L0, R0 = len(bt_span), len(la_span)
        for s2, a2, v2 in verses:
            n2 = len(v2)
            uv2 = [x[0] for x in v2]
            for i2 in range(n2):
                if i2 >= L0 and i2 + R0 < n2:
                    if uv2[i2] == target_u and tuple(uv2[i2 - L0 : i2]) == bt_span and tuple(uv2[i2 + 1 : i2 + 1 + R0]) == la_span:
                        if v2[i2][1] != default_d:
                            picked = False
                            for L, R in WINDOW_SHAPES:
                                if L < L0 or R < R0 or (L == L0 and R == R0):
                                    continue
                                if i2 >= L and i2 + R < n2:
                                    k2 = (tuple(uv2[i2 - L : i2]), target_u, tuple(uv2[i2 + 1 : i2 + 1 + R]))
                                    if len(global_ctx[(L, R)][k2]) == 1:
                                        if lower_tier_name in ("q_3w", "q_long") or (L + R + 1) >= 4:
                                            q_long[k2] = v2[i2][1]
                                        else:
                                            q_3w[k2] = v2[i2][1]
                                        picked = True
                                        break
                            if not picked:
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
            bt = tuple(uv[:i])
            la = tuple(uv[i + 1 : min(n, i + 9)])
            k = (bt, u, la)
            q_3w[k] = gold_d
            add_exception_for_span(bt, u, la, gold_d, "q_3w")

    for _ in range(5):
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
                    pred = pred_msa_fn(pu, u, nu, q_1w_fallback=q_1w)
                if pred != gold_d:
                    mismatches.append((s, a, i, v, pred))

        if not mismatches:
            break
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


def build_quran_fragment_bigrams(quran_tsv: Path, pred_msa_fn, pbi_map: dict, nbi_map: dict, veto_corpora, max_word_len: int = 12):
    """Quran fragment fallback bigrams, so a partial ayah typed on its own still gets the Quran's vocalization.

    The exact Quran passes key on the shortest context that is unique inside the ayah set, which is often a
    word outside the part a reader types (e.g. 35:34 «...الحزن إن ربنا»). These extra prev/next-word bigrams
    cover that case. A word pair qualifies only when it reads the same way in all 6,236 ayat, the MSA passes
    get it wrong, the difference is more than dagger-alif spelling style, and the same pair is never read
    differently by the majority of the MSA/Tashkeela training text.
    """
    verses = []
    for line in quran_tsv.open("r", encoding="utf-8"):
        line = line.rstrip("\n")
        if not line:
            continue
        _, _, txt = line.split("\t")
        verses.append([parse_word(w) for w in txt.split()])

    q_prev = defaultdict(Counter)
    q_next = defaultdict(Counter)
    for v in verses:
        for i, (u, d) in enumerate(v):
            if i:
                q_prev[(v[i - 1][0], u)][d] += 1
            if i + 1 < len(v):
                q_next[(u, v[i + 1][0])][d] += 1

    def no_dagger(d):
        return tuple(x.replace(DAGGER, "") for x in d)

    def ok_len(a: str, b: str) -> bool:
        return 1 <= len(a) <= 10 and 1 <= len(b) <= max_word_len

    cand_prev, cand_next = {}, {}
    for v in verses:
        uv = [x[0] for x in v]
        for i, (u, d) in enumerate(v):
            if i:
                k = (uv[i - 1], u)
                if k not in cand_prev and k not in pbi_map and len(q_prev[k]) == 1 and ok_len(*k):
                    base = pred_msa_fn(uv[i - 1], u, None)
                    if no_dagger(base) != no_dagger(d):
                        cand_prev[k] = d
            if i + 1 < len(v):
                k = (u, uv[i + 1])
                if k not in cand_next and k not in nbi_map and len(q_next[k]) == 1 and ok_len(*k):
                    base = pred_msa_fn(None, u, uv[i + 1])
                    if no_dagger(base) != no_dagger(d):
                        cand_next[k] = d

    seen_prev = defaultdict(Counter)
    seen_next = defaultdict(Counter)
    for corpus in veto_corpora:
        for sent in corpus:
            for i, (u, d) in enumerate(sent):
                if i and (sent[i - 1][0], u) in cand_prev:
                    seen_prev[(sent[i - 1][0], u)][d] += 1
                if i + 1 < len(sent) and (u, sent[i + 1][0]) in cand_next:
                    seen_next[(u, sent[i + 1][0])][d] += 1

    def agrees(k, d, seen) -> bool:
        c = seen.get(k)
        return not c or c.most_common(1)[0][0] == d

    frag_prev = {k: d for k, d in cand_prev.items() if agrees(k, d, seen_prev)}
    frag_next = {k: d for k, d in cand_next.items() if agrees(k, d, seen_next)}
    print(
        f"Quran fragment bigrams: prev={len(frag_prev):,}/{len(cand_prev):,}, "
        f"next={len(frag_next):,}/{len(cand_next):,} (kept/candidates)"
    )
    return frag_prev, frag_next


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
    quran_fragments: bool = True,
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
    tash_sents = []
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

    if quran_fragments and quran_tsv and quran_tsv.exists():
        frag_prev, frag_next = build_quran_fragment_bigrams(
            quran_tsv, pred_msa, pbi_map, nbi_map, (msa_sents, tash_sents), max_word_len
        )
        prev_bigrams.extend((a, b, d) for (a, b), d in frag_prev.items())
        next_bigrams.extend((a, b, d) for (a, b), d in frag_next.items())
        pbi_map.update(frag_prev)
        nbi_map.update(frag_next)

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
    st.mapping = dict(mapping)
    return buildLookup([st], flags=flags)


def make_mult_lookup(mapping: dict, flags: int = 0):
    st = ot.MultipleSubst()
    st.Format = 1
    st.mapping = {k: list(v) for k, v in mapping.items()}
    return buildLookup([st], flags=flags)


def make_lig_lookup(lig_map: dict, flags: int = 0):
    st = ot.LigatureSubst()
    st.Format = 1
    st.ligatures = {}
    for first, entries in lig_map.items():
        ligs = []
        for comps, out_g in sorted(entries, key=lambda x: -len(x[0])):
            lig = ot.Ligature()
            lig.Component = list(comps)
            lig.CompCount = len(comps) + 1
            lig.LigGlyph = out_g
            ligs.append(lig)
        st.ligatures[first] = ligs
    return buildLookup([st], flags=flags)


def make_class_def(class_map: dict):
    cd = ot.ClassDef()
    cd.classDefs = dict(class_map)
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

    max_cls_id = max(rules_by_first_class.keys(), default=0)
    classdef_est = 6 * (len(input_class_map) + len(backtrack_class_map) + len(lookahead_class_map)) // 3
    base_overhead = max(2200, 64 + 2 * (max_cls_id + 1) + min(classdef_est, 8000))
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
                cur_bytes += 4 + 2 * len(cls_to_glyphs[cls_id])
            cur_buckets[cls_id].append(r)
            cur_bytes += rb
    flush()
    return subtables


# ---------------------------------------------------------------------------
# 3. Airtight Arabic Letter Discovery, Two-Tone COLR/CPAL, and Metadata
# ---------------------------------------------------------------------------
def add_empty_glyph(font: TTFont, name: str, gdef_class: int = 1):
    font["glyf"].glyphs[name] = Glyph()
    font["hmtx"][name] = (0, 0)
    if "GDEF" in font and font["GDEF"].table.GlyphClassDef:
        font["GDEF"].table.GlyphClassDef.classDefs[name] = gdef_class


def _is_arabic_letter_codepoint(cp: int) -> bool:
    """True strictly for Unicode Arabic Letter codepoints (Lo/Lm), excluding U+0640 tatweel,
    Arabic punctuation (، ؛ ؟), digits (٠..٩, ۰..۹), ornate parens (﴿ ﴾), and symbols.
    """
    if cp == 0x0640:
        return False
    in_arabic_block = (
        (0x0600 <= cp <= 0x06FF)
        or (0x0750 <= cp <= 0x077F)
        or (0x0870 <= cp <= 0x08FF)
        or (0xFB50 <= cp <= 0xFDFF)
        or (0xFE70 <= cp <= 0xFEFF)
    )
    if not in_arabic_block:
        return False
    return unicodedata.category(chr(cp)) in ("Lo", "Lm")


def _is_temp_tashkeel_glyph(gname: str) -> bool:
    if gname.startswith("tashkeel."):
        return True
    if gname.endswith((".E", ".DM", ".DE", ".DSE")):
        return True
    for suf in (".L", ".DL"):
        idx = gname.rfind(suf)
        if idx != -1 and gname[idx + len(suf) :].isdigit():
            return True
    return False


def discover_arabic_letter_glyphs(font: TTFont) -> list[str]:
    """Discover all true Arabic letter base/ligature glyphs via Unicode Letter cmap seeds + GSUB traversal.

    Guarantees 0 punctuation (`uni060C`, `uni061B`, `uni061F`), 0 digits (`uni0660..0669`, `uni06F0..06F9`),
    0 ornate parens (`uniFD3E`, `uniFD3F`), and 0 tatweel/kashida stretchers across Kitab & Scheherazade New.
    """
    cmap = font.getBestCmap() or {}
    gdef_cls = (
        font["GDEF"].table.GlyphClassDef.classDefs
        if "GDEF" in font and font["GDEF"].table.GlyphClassDef
        else {}
    )
    gsub = font["GSUB"].table
    non_letter_cmap_glyphs = {g for cp, g in cmap.items() if not _is_arabic_letter_codepoint(cp)}
    reached = {
        g for cp, g in cmap.items()
        if _is_arabic_letter_codepoint(cp) and gdef_cls.get(g, 1) != 3
    }

    def is_valid_target(g: str) -> bool:
        if g in reached or gdef_cls.get(g, 1) == 3 or g in non_letter_cmap_glyphs or _is_temp_tashkeel_glyph(g):
            return False
        gl = g.lower()
        return "kashida" not in gl and "0640" not in g

    changed = True
    while changed:
        changed = False
        for lk in gsub.LookupList.Lookup:
            for st in lk.SubTable:
                inner = st.ExtSubTable if hasattr(st, "ExtSubTable") else st
                ltype = getattr(st, "ExtensionLookupType", lk.LookupType)
                if ltype == 1:
                    for k, v in inner.mapping.items():
                        if k in reached and is_valid_target(v):
                            reached.add(v)
                            changed = True
                elif ltype == 2:
                    for k, vs in inner.mapping.items():
                        if k in reached:
                            for v in vs:
                                if is_valid_target(v):
                                    reached.add(v)
                                    changed = True
                elif ltype == 3:
                    for k, vs in inner.alternates.items():
                        if k in reached:
                            for v in vs:
                                if is_valid_target(v):
                                    reached.add(v)
                                    changed = True
                elif ltype == 4:
                    for first, ligs in inner.ligatures.items():
                        for lig in ligs:
                            comps = [first] + list(lig.Component)
                            if any(c in reached for c in comps) and is_valid_target(lig.LigGlyph):
                                reached.add(lig.LigGlyph)
                                changed = True

    gmap = font.getReverseGlyphMap()
    return sorted(reached, key=gmap.__getitem__)


def _append_colr_layer_glyph(font: TTFont, name: str, glyph_obj: Glyph, adv_lsb: tuple[int, int]):
    order = list(font.getGlyphOrder())
    if name not in order:
        order.append(name)
    font["glyf"].glyphs[name] = glyph_obj
    font["hmtx"][name] = adv_lsb
    if "GDEF" in font and font["GDEF"].table.GlyphClassDef:
        font["GDEF"].table.GlyphClassDef.classDefs[name] = 3
    font.setGlyphOrder(order)
    font["glyf"].glyphOrder = order


def _split_two_tone_hamza_vowel(font: TTFont, gname: str) -> list[tuple[str, int]] | None:
    """Split combined hamza+vowel glyphs (`uni0654064E`, `uni0654064F`, `.filled`, `.short`)
    into two COLR v0 layers: (hamza, 0xFFFF foreground ink) + (vowel, 0 harakat tint).
    """
    glyf = font["glyf"]
    if gname not in glyf or glyf[gname].numberOfContours == 0:
        return None
    src = glyf[gname]
    adv_lsb = font["hmtx"][gname]
    hamza_name = f"{gname}.colr.hamza"
    vowel_name = f"{gname}.colr.vowel"

    if src.isComposite():
        hamza_comps = [c for c in src.components if "hamza" in c.glyphName.lower() or "0654" in c.glyphName]
        vowel_comps = [c for c in src.components if c not in hamza_comps]
        if len(hamza_comps) == 1 and vowel_comps:
            hg = Glyph()
            hg.numberOfContours = -1
            hg.components = [copy.deepcopy(hamza_comps[0])]
            vg = Glyph()
            vg.numberOfContours = -1
            vg.components = [copy.deepcopy(c) for c in vowel_comps]
            _append_colr_layer_glyph(font, hamza_name, hg, adv_lsb)
            _append_colr_layer_glyph(font, vowel_name, vg, adv_lsb)
            return [(hamza_name, FOREGROUND_COLOR_INDEX), (vowel_name, 0)]
        return None

    # Simple outline (e.g. uni0654064F.short): split lowest contour (hamza) from upper contours (damma)
    if src.numberOfContours < 2:
        return None
    coords, end_pts, flags = src.getCoordinates(glyf)
    contours = []
    start = 0
    for ep in end_pts:
        cc = coords[start : ep + 1]
        cf = flags[start : ep + 1]
        ys = [pt[1] for pt in cc]
        contours.append((min(ys), max(ys), cc, cf))
        start = ep + 1
    sorted_idx = sorted(range(len(contours)), key=lambda i: contours[i][0])
    hamza_idx = sorted_idx[0]
    if contours[hamza_idx][1] >= min(contours[i][0] for i in sorted_idx[1:]):
        return None

    def build_simple(indices):
        g = Glyph()
        g.numberOfContours = len(indices)
        all_pts, all_flags, all_ends = [], array.array("B"), []
        for idx in indices:
            _, _, cc, cf = contours[idx]
            all_pts.extend(cc)
            all_flags.extend(cf)
            all_ends.append(len(all_pts) - 1)
        g.coordinates = GlyphCoordinates(all_pts)
        g.flags = all_flags
        g.endPtsOfContours = all_ends
        g.program = ttProgram.Program()
        g.program.fromBytecode(b"")
        g.recalcBounds(glyf)
        return g

    _append_colr_layer_glyph(font, hamza_name, build_simple([hamza_idx]), adv_lsb)
    _append_colr_layer_glyph(font, vowel_name, build_simple(sorted_idx[1:]), adv_lsb)
    return [(hamza_name, FOREGROUND_COLOR_INDEX), (vowel_name, 0)]


def add_colr_palettes(font: TTFont):
    glyf = font["glyf"]
    mark_glyphs = {
        "uni064B", "uni064C", "uni064C.sixNine",
        "uni064D", "uni064D.lowered",
        "uni064E", "uni064E06E2",
        "uni064F", "uni064F.filled", "uni064F.short", "uni064F06E2", "uni064F06E2.short",
        "uni0650", "uni0650.lowered", "uni065006E2", "uni065006ED",
        "uni0651", "uni0652", "uni0652.downOpen", "uni0652.leftOpen",
        "uni0651064B", "uni0651064C", "uni0651064C.sixNine", "uni0651064D", "uni0651064E",
        "uni0651064F", "uni0651064F.filled", "uni0651064F.short", "uni06510650",
        "uni0670", "uni0670.large", "uni0670.isol", "uni0670.lellah", "uni06510670",
    }
    layers = {}
    for g in sorted(mark_glyphs):
        if g in glyf and glyf[g].numberOfContours != 0:
            layers[g] = [(g, 0)]

    # Two-tone COLR v0 on hamza+vowel ligatures: hamza in foreground ink (0xFFFF), vowel in palette 0!
    for hg in ("uni0654064E", "uni0654064F", "uni0654064F.filled", "uni0654064F.short"):
        split = _split_two_tone_hamza_vowel(font, hg)
        if split is not None:
            layers[hg] = split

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


# ---------------------------------------------------------------------------
# 4. Font compilation
# ---------------------------------------------------------------------------
def compile_font(
    base_font_path: Path,
    model: dict,
    out_ttf: Path,
    out_woff2: Path | None,
    *,
    family: str = "Tashkeel Kitab",
    max_len_tag: int = 9,
):
    assert max_len_tag >= 9, f"max_len_tag must be >= 9, got {max_len_tag}"
    t0 = time.time()
    font = TTFont(base_font_path)
    font.flavor = None
    cmap = font.getBestCmap() or {}
    order = list(font.getGlyphOrder())
    existing = set(order)

    A = [cmap.get(ord(c), f"uni{ord(c):04X}") for c in ARABIC_LETTERS]
    L = {k: [f"{g}.L{k}" for g in A] for k in range(1, max_len_tag + 1)}
    E = [f"{g}.E" for g in A]
    DM = [f"{g}.DM" for g in A]
    DL = {k: [f"{g}.DL{k}" for g in A] for k in range(2, max_len_tag + 1)}
    DE = [f"{g}.DE" for g in A]
    DSE = [f"{g}.DSE" for g in A]

    # Transparent alias glyphs (U+0671 Alif Wasla, U+06CC Farsi Yeh, U+06A9 Keheh)
    active_aliases: dict[str, int] = {}
    alias_nom: dict[str, str] = {}
    alias_L: dict[str, dict[int, str]] = {}
    alias_E: dict[str, str] = {}
    alias_DM: dict[str, str] = {}
    alias_DL: dict[str, dict[int, str]] = {}
    alias_DE: dict[str, str] = {}
    alias_DSE: dict[str, str] = {}
    for ach, canon_ch in LETTER_ALIASES.items():
        gn = cmap.get(ord(ach))
        if gn and gn in existing and gn not in A:
            active_aliases[ach] = LETTER_TO_IDX[canon_ch]
            alias_nom[ach] = gn
            alias_L[ach] = {k: f"{gn}.L{k}" for k in range(1, max_len_tag + 1)}
            alias_E[ach] = f"{gn}.E"
            alias_DM[ach] = f"{gn}.DM"
            alias_DL[ach] = {k: f"{gn}.DL{k}" for k in range(2, max_len_tag + 1)}
            alias_DE[ach] = f"{gn}.DE"
            alias_DSE[ach] = f"{gn}.DSE"

    # Temporary syntactic space glyphs (Pass 2S), E_SKIP glyphs (Pass 2S), and helper marks
    SP_PREP = "tashkeel.sp.prep"
    SP_ACC = "tashkeel.sp.acc"
    SP_AN = "tashkeel.sp.an"
    SP_SUBJ = "tashkeel.sp.subj"
    SP_JUSS = "tashkeel.sp.juss"
    SYN_SPACES = [SP_PREP, SP_ACC, SP_AN, SP_SUBJ, SP_JUSS]

    E_SKIP = [f"tashkeel.p2s.eskip.{i}" for i in range(36)]
    AL_E_SKIP = {ach: f"tashkeel.p2s.eskip.u{ord(ach):04x}" for ach in active_aliases}

    BLANK_MARK = "tashkeel.blank"
    USER_SHADDA_MARK = "tashkeel.user_shadda"
    TATWEEL_NOMINAL = cmap.get(0x0640, "uni0640")
    HAS_TATWEEL = TATWEEL_NOMINAL in existing
    TATWEEL_MARK = "tashkeel.tatweel"
    WAQF_SPACE_MARK = "tashkeel.waqf_space"

    space_glyphs = list(dict.fromkeys(g for g in (cmap.get(0x20, "space"), cmap.get(0xA0, "uni00A0")) if g and g in existing))

    new_base_glyphs = []
    for k in range(1, max_len_tag + 1):
        new_base_glyphs.extend(L[k])
    for k in range(2, max_len_tag + 1):
        new_base_glyphs.extend(DL[k])
    new_base_glyphs.extend(E + DM + DE + DSE + SYN_SPACES + E_SKIP)
    for ach in active_aliases:
        for k in range(1, max_len_tag + 1):
            new_base_glyphs.append(alias_L[ach][k])
        for k in range(2, max_len_tag + 1):
            new_base_glyphs.append(alias_DL[ach][k])
        new_base_glyphs.extend([alias_E[ach], alias_DM[ach], alias_DE[ach], alias_DSE[ach], AL_E_SKIP[ach]])

    for g in new_base_glyphs:
        if g not in existing:
            order.append(g)
            existing.add(g)
            add_empty_glyph(font, g, gdef_class=1)

    active_waqf_symbols = {nom: tmp for nom, tmp in WAQF_SYMBOL_REMAP.items() if nom in existing}
    active_waqf_marks = [g for g in WAQF_COMBINING_GLYPHS if g in existing] + list(active_waqf_symbols.values())
    new_mark_glyphs = [BLANK_MARK, USER_SHADDA_MARK]
    if HAS_TATWEEL:
        new_mark_glyphs.append(TATWEEL_MARK)
    new_mark_glyphs.extend(active_waqf_symbols.values())
    if active_waqf_marks and space_glyphs:
        new_mark_glyphs.append(WAQF_SPACE_MARK)

    for g in new_mark_glyphs:
        if g not in existing:
            order.append(g)
            existing.add(g)
            add_empty_glyph(font, g, gdef_class=3)

    font.setGlyphOrder(order)
    font["glyf"].glyphOrder = order
    gmap = font.getReverseGlyphMap()

    all_A = list(A) + [alias_nom[a] for a in active_aliases]
    all_L = {k: list(L[k]) + [alias_L[a][k] for a in active_aliases] for k in range(1, max_len_tag + 1)}

    def expand_alias_cov(cov: list[str]) -> list[str]:
        if not active_aliases:
            return cov
        out = list(cov)
        gset = set(out)
        for ach, cidx in active_aliases.items():
            pairs = [
                (A[cidx], alias_nom[ach]), (DM[cidx], alias_DM[ach]),
                (E[cidx], alias_E[ach]), (DE[cidx], alias_DE[ach]), (DSE[cidx], alias_DSE[ach]),
                (E_SKIP[cidx], AL_E_SKIP[ach]),
            ]
            for k in range(1, max_len_tag + 1):
                pairs.append((L[k][cidx], alias_L[ach][k]))
            for k in range(2, max_len_tag + 1):
                pairs.append((DL[k][cidx], alias_DL[ach][k]))
            for cg, ag in pairs:
                if cg in gset and ag not in gset:
                    out.append(ag)
                    gset.add(ag)
        return out

    def expand_alias_cls(cls_map: dict[str, int]) -> dict[str, int]:
        if not active_aliases:
            return cls_map
        out = dict(cls_map)
        for ach, cidx in active_aliases.items():
            pairs = [
                (A[cidx], alias_nom[ach]), (DM[cidx], alias_DM[ach]),
                (E[cidx], alias_E[ach]), (DE[cidx], alias_DE[ach]), (DSE[cidx], alias_DSE[ach]),
                (E_SKIP[cidx], AL_E_SKIP[ach]),
            ]
            for k in range(1, max_len_tag + 1):
                pairs.append((L[k][cidx], alias_L[ach][k]))
            for k in range(2, max_len_tag + 1):
                pairs.append((DL[k][cidx], alias_DL[ach][k]))
            for cg, ag in pairs:
                if cg in out and ag not in out:
                    out[ag] = out[cg]
        return out

    to_done = {}
    for i in range(36):
        to_done[A[i]] = DM[i]
        to_done[E[i]] = DE[i]
        to_done[L[1][i]] = DSE[i]
        for k in range(2, max_len_tag + 1):
            to_done[L[k][i]] = DL[k][i]
    for ach in active_aliases:
        to_done[alias_nom[ach]] = alias_DM[ach]
        to_done[alias_E[ach]] = alias_DE[ach]
        to_done[alias_L[ach][1]] = alias_DSE[ach]
        for k in range(2, max_len_tag + 1):
            to_done[alias_L[ach][k]] = alias_DL[ach][k]

    # Atomic helper sub-lookups (18 diacritic classes -> [to_done[g], *marks])
    lookups = []
    diac_lk_idx = {}
    for d in DIAC_CLASSES:
        marks = DIAC_TO_MARK_GLYPHS[d]
        if not marks:
            lk = make_single_lookup(to_done, flags=0)
        else:
            lk = make_mult_lookup({g: [dg] + marks for g, dg in to_done.items()}, flags=0)
        diac_lk_idx[d] = len(lookups)
        lookups.append(lk)

    a_to_L_idx = {}
    for k in range(1, max_len_tag + 1):
        m = {A[i]: L[k][i] for i in range(36)}
        for ach in active_aliases:
            m[alias_nom[ach]] = alias_L[ach][k]
        a_to_L_idx[k] = len(lookups)
        lookups.append(make_single_lookup(m, flags=0))

    e_map = {A[i]: E[i] for i in range(36)}
    for ach in active_aliases:
        e_map[alias_nom[ach]] = alias_E[ach]
    a_to_E_idx = len(lookups)
    lookups.append(make_single_lookup(e_map, flags=0))
    protect_done_idx = diac_lk_idx[""]

    sp_to_idx = {}
    for sp_g in SYN_SPACES:
        sp_to_idx[sp_g] = len(lookups)
        lookups.append(make_single_lookup({s: sp_g for s in space_glyphs}, flags=0))

    ccmp_main_indices = []

    # ------------------------------------------------------------------
    # PASS 0-pre: Hide tatweel (U+0640), GDEF-1 waqf symbols (۞/۩), and extra spaces after waqf marks
    # ------------------------------------------------------------------
    pre_hide_map = dict(active_waqf_symbols)
    if HAS_TATWEEL:
        pre_hide_map[TATWEEL_NOMINAL] = TATWEEL_MARK
    if pre_hide_map:
        ccmp_main_indices.append(len(lookups))
        lookups.append(make_single_lookup(pre_hide_map, flags=0))

    if active_waqf_marks and space_glyphs:
        sp_to_waqf_idx = len(lookups)
        lookups.append(make_single_lookup({s: WAQF_SPACE_MARK for s in space_glyphs}, flags=0))
        bt_waqf = {w: 1 for w in active_waqf_marks}
        for s in space_glyphs:
            bt_waqf[s] = 2
        bt_waqf[WAQF_SPACE_MARK] = 2  # inductive collapse for consecutive waqfs (e.g. Quran 36:52 `ۜ ۗ`)
        st_waqf = make_chain_fmt2_subtable(
            gmap, {s: 1 for s in space_glyphs}, bt_waqf, {},
            {1: [([1, 2], [], [], [(0, sp_to_waqf_idx)])]},
            space_glyphs,
        )
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup([st_waqf], flags=0))

    # ------------------------------------------------------------------
    # PASS 0A & 0B: Word-start length tagging (@L1..@L{max_len_tag}) & word-end (@E) [IgnoreMarks]
    # ------------------------------------------------------------------
    p0a_bt = {g: 1 for g in all_A + [x for k in range(1, max_len_tag + 1) for x in all_L[k]]}
    p0a_inp = {g: 1 for g in all_A}
    p0a_la = {g: 1 for g in all_A}
    p0a_rule_list = [([1], [], [], [])]
    for k in range(max_len_tag, 1, -1):
        p0a_rule_list.append(([], [], [1] * (k - 1), [(0, a_to_L_idx[k])]))
    p0a_rule_list.append(([], [], [], [(0, a_to_L_idx[1])]))
    st_p0a = make_chain_fmt2_subtable(gmap, p0a_inp, p0a_bt, p0a_la, {1: p0a_rule_list}, all_A)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p0a], flags=IGNORE_MARKS))

    p0b_rules = {1: [([], [], [1], []), ([], [], [], [(0, a_to_E_idx)])]}
    st_p0b = make_chain_fmt2_subtable(gmap, p0a_inp, {}, p0a_la, p0b_rules, all_A)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p0b], flags=IGNORE_MARKS))

    # ------------------------------------------------------------------
    # PASS 1A & 1B: Improved partial-vocalization guard [flags=0]
    #   - Locks letters on vocalization marks (incl. shadda+V, reversed V+shadda, post-tatweel marks,
    #     carrier-alif tanwin Xاً/Xىً/Xاًّ/Xّاً, keyboard لاَ/لاَّ)
    #   - Pre-locks U+0671 Alif Wasla (no vowel on wasla), Hijri هـ, and plain ا before standalone ّ (لاّ)
    #   - Tags standalone shadda (e.g. أسّسْتُ, إنّ, هلاّ) as tashkeel.user_shadda so Passes 2-4 place the vowel
    # ------------------------------------------------------------------
    prelock_glyphs = set()
    for ach in PRELOCK_ALIASES:
        if ach in active_aliases:
            prelock_glyphs.update([alias_nom[ach], alias_E[ach]] + [alias_L[ach][k] for k in range(1, max_len_tag + 1)])

    hijri_heh = L[1][LETTER_TO_IDX["ه"]]
    lam_idx = LETTER_TO_IDX["ل"]
    alif_idx = LETTER_TO_IDX["ا"]
    maqsura_idx = LETTER_TO_IDX["ى"]
    nonfinal_lams = {A[lam_idx]} | {L[k][lam_idx] for k in range(2, max_len_tag + 1)}
    plain_alifs = {A[alif_idx], E[alif_idx]}

    all_unlocked = list(to_done.keys())
    p1a_inp = {}
    for g in all_unlocked:
        if g in prelock_glyphs:
            p1a_inp[g] = 2
        elif g == hijri_heh and HAS_TATWEEL:
            p1a_inp[g] = 3
        elif g in nonfinal_lams:
            p1a_inp[g] = 4
        elif g in plain_alifs:
            p1a_inp[g] = 5
        else:
            p1a_inp[g] = 1

    p1a_la = {}
    for m in USER_VOWEL_MARK_GLYPHS:
        if m in gmap:
            p1a_la[m] = 5 if m == "uni064B" else 1
    if "uni0651" in gmap:
        p1a_la["uni0651"] = 2
    if HAS_TATWEEL:
        p1a_la[TATWEEL_MARK] = 3
    for hm in ("uni0654", "uni0655", "uni0653"):
        if hm in gmap and hm not in p1a_la:
            p1a_la[hm] = 4
    p1a_la[E[alif_idx]] = 6
    p1a_la[E[maqsura_idx]] = 6
    p1a_la[A[alif_idx]] = 7
    if "\u0671" in active_aliases:
        p1a_la[alias_E["\u0671"]] = 6
        p1a_la[alias_nom["\u0671"]] = 7

    lock_act = [(0, protect_done_idx)]
    has_fathatan = any(v == 5 for v in p1a_la.values())
    vowel_cls_list = [1, 5] if has_fathatan else [1]
    vowel_lock_rules = []
    for vc in vowel_cls_list:
        vowel_lock_rules.append(([], [], [vc], lock_act))
        vowel_lock_rules.append(([], [], [2, vc], lock_act))
    if HAS_TATWEEL:
        for vc in vowel_cls_list:
            vowel_lock_rules.append(([], [], [3, vc], lock_act))
            vowel_lock_rules.append(([], [], [3, 2, vc], lock_act))
            vowel_lock_rules.append(([], [], [3, 3, vc], lock_act))
    if any(v == 4 for v in p1a_la.values()):
        for vc in vowel_cls_list:
            vowel_lock_rules.append(([], [], [4, vc], lock_act))
            vowel_lock_rules.append(([], [], [4, 2, vc], lock_act))
    if has_fathatan:
        vowel_lock_rules.extend([
            ([], [], [6, 5], lock_act),
            ([], [], [6, 2, 5], lock_act),
            ([], [], [2, 6, 5], lock_act),
        ])

    lam_alif_vowel_rules = [
        ([], [], [6, 1], lock_act),
        ([], [], [6, 2, 1], lock_act),
        ([], [], [7, 1], lock_act),
        ([], [], [7, 2, 1], lock_act),
    ]
    if has_fathatan:
        lam_alif_vowel_rules.extend([([], [], [7, 5], lock_act), ([], [], [7, 2, 5], lock_act)])

    p1a_rules = {
        1: list(vowel_lock_rules),
        4: list(vowel_lock_rules) + lam_alif_vowel_rules,
        5: list(vowel_lock_rules) + [([], [], [2], lock_act)],
    }
    if prelock_glyphs:
        p1a_rules[2] = [([], [], [], lock_act)]
    if HAS_TATWEEL:
        p1a_rules[3] = [([], [], [3], lock_act)] + list(vowel_lock_rules)

    st_p1a = make_chain_fmt2_subtable(gmap, p1a_inp, {}, p1a_la, p1a_rules, all_unlocked)
    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup([st_p1a], flags=0))

    if "uni0651" in gmap:
        shadda_to_user_idx = len(lookups)
        lookups.append(make_single_lookup({"uni0651": USER_SHADDA_MARK}, flags=0))
        p1b_bt = {g: 1 for g in all_unlocked if g not in prelock_glyphs}
        p1b_bt[DM[alif_idx]] = 3
        p1b_bt[DE[alif_idx]] = 3
        p1b_la = {m: 1 for m in USER_VOWEL_MARK_GLYPHS if m in gmap}
        p1b_rules = [
            ([], [], [1], []),
            ([1], [], [], [(0, shadda_to_user_idx)]),
            ([3], [], [], [(0, shadda_to_user_idx)]),
        ]
        if HAS_TATWEEL:
            p1b_bt[TATWEEL_MARK] = 2
            p1b_rules.append(([2, 1], [], [], [(0, shadda_to_user_idx)]))
        st_p1b = make_chain_fmt2_subtable(gmap, {"uni0651": 1}, p1b_bt, p1b_la, {1: p1b_rules}, ["uni0651"])
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup([st_p1b], flags=0))

    # ------------------------------------------------------------------
    # Shared class maps for Quran, Bigrams, and Lexicon (including aliases!)
    # ------------------------------------------------------------------
    word_inp_cls = {}
    for i in range(36):
        word_inp_cls[A[i]] = 1 + i
        word_inp_cls[DM[i]] = 1 + i
        word_inp_cls[E[i]] = 37 + i
        word_inp_cls[DE[i]] = 37 + i
        word_inp_cls[L[1][i]] = 73 + i
        for k in range(2, max_len_tag + 1):
            word_inp_cls[L[k][i]] = 73 + (k - 1) * 36 + i
            word_inp_cls[DL[k][i]] = 73 + (k - 1) * 36 + i
    word_inp_cls = expand_alias_cls(word_inp_cls)
    lex_inp_cls = word_inp_cls

    def word_input_classes(w: str):
        n = len(w)
        lk = min(n, max_len_tag)
        cls0 = 73 + (lk - 1) * 36 + LETTER_TO_IDX[w[0]]
        if n == 1:
            return cls0, []
        tail = [1 + LETTER_TO_IDX[ch] for ch in w[1:-1]] + [37 + LETTER_TO_IDX[w[-1]]]
        return cls0, tail

    prev_bt_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for k in range(1, max_len_tag + 1):
            prev_bt_cls[L[k][i]] = 2 + i
        for k in range(2, max_len_tag + 1):
            prev_bt_cls[DL[k][i]] = 2 + i
        prev_bt_cls[DSE[i]] = 2 + i
        for g in (A[i], E[i], DM[i], DE[i]):
            prev_bt_cls[g] = 38 + i
    prev_bt_cls = expand_alias_cls(prev_bt_cls)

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
        res = []
        for pw in reversed(words_tuple):
            res.extend(prev_word_bt_classes(pw))
        return res

    next_la_cls = {g: 1 for g in space_glyphs}
    for i in range(36):
        for g in (E[i], L[1][i], DE[i], DSE[i]):
            next_la_cls[g] = 2 + i
        for k in range(2, max_len_tag + 1):
            next_la_cls[L[k][i]] = 38 + i
            next_la_cls[DL[k][i]] = 38 + i
        for g in (A[i], DM[i]):
            next_la_cls[g] = 38 + i
    next_la_cls = expand_alias_cls(next_la_cls)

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
    # PASS 2Q-4: Standalone 1-word Quran ayat (runs AFTER bigrams!)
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
    # PASS 2S: General Arabic Syntactic Case Rules (exact mirror of predict_syntax_last!)
    #   2S-A:  Tag spaces following PREPS / ACC / AN / SUBJ / JUSS
    #   2S-B1: Compact Format-2 (Tier 0 mabni skip, Tier 1A pre-الـ sandhi, Tier 2 diptotes,
    #          Tier 3 geminate/nisba final-shadda preservation, Tier 4 broken -ات)
    #   2S-B2: General Format-3 families (with pronoun-suffix & alias protection)
    #   2S-C:  Restore E_SKIP -> E before Pass 3 Lexicon
    # ------------------------------------------------------------------
    eskip_map = {E[i]: E_SKIP[i] for i in range(36)}
    unskip_map = {E_SKIP[i]: E[i] for i in range(36)}
    for ach in active_aliases:
        eskip_map[alias_E[ach]] = AL_E_SKIP[ach]
        unskip_map[AL_E_SKIP[ach]] = alias_E[ach]
    lk_eskip_idx = len(lookups)
    lookups.append(make_single_lookup(eskip_map, flags=0))

    sp_tag_inp = {g: 1 for g in space_glyphs}
    sp_tag_rules = {1: []}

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

    # Step 2S-B1: Compact Format-2 rules (Tiers 0, 1A, 2, 3, 4)
    k_range = range(2, max_len_tag + 1)
    k_range_3 = range(3, max_len_tag + 1)
    cov_any_space = space_glyphs + SYN_SPACES

    e_inp_cls = expand_alias_cls({E[i]: 1 + i for i in range(36)})
    syn_word_bt_cls = {}
    for i in range(36):
        for k in k_range:
            syn_word_bt_cls[L[k][i]] = 2 + i
            syn_word_bt_cls[DL[k][i]] = 2 + i
        syn_word_bt_cls[A[i]] = 38 + i
        syn_word_bt_cls[DM[i]] = 38 + i
    syn_word_bt_cls = expand_alias_cls(syn_word_bt_cls)

    def word_prefix_bt(w: str):
        res = [38 + LETTER_TO_IDX[w[idx]] for idx in range(len(w) - 2, 0, -1)]
        res.append(2 + LETTER_TO_IDX[w[0]])
        return res

    syn_la_al_cls = {g: 1 for g in cov_any_space}
    for k in k_range_3:
        syn_la_al_cls[L[k][alif_idx]] = 2
        syn_la_al_cls[DL[k][alif_idx]] = 2
    syn_la_al_cls[A[lam_idx]] = 3
    syn_la_al_cls[DM[lam_idx]] = 3
    syn_la_al_cls = expand_alias_cls(syn_la_al_cls)

    b1_subtables = []
    # Tier 0: Exact indeclinable / false-positive skip (`E -> E_SKIP`)
    t0_buckets = defaultdict(list)
    for w in sorted(SYN_SKIP_WORDS, key=lambda s: (-len(s), s)):
        if 2 <= len(w) <= 12:
            t0_buckets[1 + LETTER_TO_IDX[w[-1]]].append((word_prefix_bt(w), [], [], [(0, lk_eskip_idx)]))
    b1_subtables.extend(build_chunked_chain_subtables(gmap, e_inp_cls, syn_word_bt_cls, {}, t0_buckets))

    # Tier 1A: Pre-الـ sandhi (التقاء الساكنين)
    t1_buckets = defaultdict(list)
    for w, target_d in sorted(SYN_ILTIQA_BEFORE_AL.items(), key=lambda kv: (-len(kv[0]), kv[0])):
        t1_buckets[1 + LETTER_TO_IDX[w[-1]]].append((word_prefix_bt(w), [], [1, 2, 3], [(0, diac_lk_idx[target_d])]))
    b1_subtables.extend(build_chunked_chain_subtables(gmap, e_inp_cls, syn_word_bt_cls, syn_la_al_cls, t1_buckets))

    # Tier 2: Diptote proper names after SP_PREP -> fatha
    t2_bt_cls = dict(syn_word_bt_cls)
    t2_bt_cls[SP_PREP] = 74
    t2_buckets = defaultdict(list)
    for w in sorted(SYN_DIPTOTE_NAMES, key=lambda s: (-len(s), s)):
        if 2 <= len(w) <= 12:
            t2_buckets[1 + LETTER_TO_IDX[w[-1]]].append((word_prefix_bt(w) + [74], [], [], [(0, diac_lk_idx["\u064e"])]))
    b1_subtables.extend(build_chunked_chain_subtables(gmap, e_inp_cls, t2_bt_cls, {}, t2_buckets))

    # Tier 3: Final-shadda geminate & nisba preservation (الـ and attached بالـ/كالـ/للـ)
    t3_bt_cls = dict(syn_word_bt_cls)
    t3_bt_cls[SP_PREP] = 74
    t3_bt_cls[SP_ACC] = 75
    t3_bt_cls[SP_AN] = 75
    t3_buckets = defaultdict(list)
    for w in sorted(SYN_FINAL_SHADDA_AL, key=lambda s: (-len(s), s)):
        pbt = word_prefix_bt(w)
        c0 = 1 + LETTER_TO_IDX[w[-1]]
        t3_buckets[c0].append((pbt + [74], [], [], [(0, diac_lk_idx["\u0651\u0650"])]))
        t3_buckets[c0].append((pbt + [75], [], [], [(0, diac_lk_idx["\u0651\u064e"])]))
        t3_buckets[c0].append((pbt, [], [], [(0, lk_eskip_idx)]))
    for w in sorted(SYN_FINAL_SHADDA_ATT, key=lambda s: (-len(s), s)):
        c0 = 1 + LETTER_TO_IDX[w[-1]]
        t3_buckets[c0].append((word_prefix_bt(w), [], [], [(0, diac_lk_idx["\u0651\u0650"])]))
    b1_subtables.extend(build_chunked_chain_subtables(gmap, e_inp_cls, t3_bt_cls, {}, t3_buckets))

    # Tier 4: Broken plurals in -ات after إن/أن -> fatha (before sound fem plural kasra!)
    t4_bt_cls = dict(syn_word_bt_cls)
    t4_bt_cls[SP_ACC] = 75
    t4_bt_cls[SP_AN] = 75
    t4_buckets = defaultdict(list)
    for w in sorted(SYN_BROKEN_AT_AL, key=lambda s: (-len(s), s)):
        if 6 <= len(w) <= 12:
            t4_buckets[1 + LETTER_TO_IDX[w[-1]]].append((word_prefix_bt(w) + [75], [], [], [(0, diac_lk_idx["\u064e"])]))
    b1_subtables.extend(build_chunked_chain_subtables(gmap, e_inp_cls, t4_bt_cls, {}, t4_buckets))

    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(b1_subtables, flags=IGNORE_MARKS))

    # Step 2S-B2: General syntactic families (Format 3, alias-aware, pronoun-suffix guarded!)
    all_mid = [A[i] for i in range(36)] + [DM[i] for i in range(36)]
    e_decl_no_ta_nun = [E[i] for i, c in enumerate(ARABIC_LETTERS) if c not in DECL_BAD_END and c not in ("ة", "ن")]
    e_ta = [E[LETTER_TO_IDX["ة"]]]
    e_nun = [E[LETTER_TO_IDX["ن"]]]
    e_mim = [E[LETTER_TO_IDX["م"]]]
    e_teh = [E[LETTER_TO_IDX["ت"]]]
    e_idafa_no_nm = [E[i] for i, c in enumerate(ARABIC_LETTERS) if c not in IDAFA_BAD_END and c not in ("ن", "م")]
    e_verb_no_nm = [E[i] for i, c in enumerate(ARABIC_LETTERS) if c not in VERB_BAD_END and c not in ("ن", "م")]
    mid_ywa = [A[LETTER_TO_IDX[c]] for c in "يوا"] + [DM[LETTER_TO_IDX[c]] for c in "يوا"]
    mid_ywahk = [A[LETTER_TO_IDX[c]] for c in "يواهك"] + [DM[LETTER_TO_IDX[c]] for c in "يواهك"]
    mid_hkt = [A[LETTER_TO_IDX[c]] for c in "هكت"] + [DM[LETTER_TO_IDX[c]] for c in "هكت"]

    def make_chain_fmt3_subtable(bt_covs: list, inp_covs: list, la_covs: list, actions: list):
        st = ot.ChainContextSubst()
        st.Format = 3
        st.BacktrackCoverage = [buildCoverage(sorted(set(expand_alias_cov(c)), key=gmap.__getitem__), gmap) for c in bt_covs]
        st.BacktrackGlyphCount = len(st.BacktrackCoverage)
        st.InputCoverage = [buildCoverage(sorted(set(expand_alias_cov(c)), key=gmap.__getitem__), gmap) for c in inp_covs]
        st.InputGlyphCount = len(st.InputCoverage)
        st.LookAheadCoverage = [buildCoverage(sorted(set(expand_alias_cov(c)), key=gmap.__getitem__), gmap) for c in la_covs]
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
    cov_mid_not_ywahk = [g for g in all_mid if g not in set(mid_ywahk)]
    cov_mid_not_hkt = [g for g in all_mid if g not in set(mid_hkt)]
    cov_mid_lam = [A[lam_idx], DM[lam_idx]]
    cov_mid_non_lam = [g for g in all_mid if g not in set(cov_mid_lam)]
    cov_mid_alif = [A[alif_idx], DM[alif_idx]]
    cov_mid_bk = [A[LETTER_TO_IDX[c]] for c in "بك"] + [DM[LETTER_TO_IDX[c]] for c in "بك"]
    cov_st_alif = [L[k][alif_idx] for k in k_range] + [DL[k][alif_idx] for k in k_range]
    cov_st_alif_3 = [L[k][alif_idx] for k in k_range_3] + [DL[k][alif_idx] for k in k_range_3]
    cov_st_lam = [L[k][lam_idx] for k in k_range] + [DL[k][lam_idx] for k in k_range]
    cov_st_bk = [L[k][LETTER_TO_IDX[c]] for c in "بك" for k in k_range] + [DL[k][LETTER_TO_IDX[c]] for c in "بك" for k in k_range]
    cov_st_wf = [L[k][LETTER_TO_IDX[c]] for c in "وف" for k in k_range] + [DL[k][LETTER_TO_IDX[c]] for c in "وف" for k in k_range]
    cov_st_non_alif = [L[k][i] for i, c in enumerate(ARABIC_LETTERS) if c != "ا" for k in k_range] + [
        DL[k][i] for i, c in enumerate(ARABIC_LETTERS) if c != "ا" for k in k_range
    ]
    cov_st_verb = [L[k][LETTER_TO_IDX[c]] for c in "يتنأ" for k in k_range] + [DL[k][LETTER_TO_IDX[c]] for c in "يتنأ" for k in k_range]
    cov_e_noun = e_decl_no_ta_nun + e_ta
    la_al_covs = [cov_any_space, cov_st_alif_3, cov_mid_lam]

    syn_fmt3_subtables = []

    def add_syn_family(
        prefix_bt_tail: list,
        min_len: int,
        target_diac: str,
        e_main: list,
        *,
        guard_nun_hk: bool = False,
        guard_mim: bool = False,
        la_covs: list | None = None,
    ):
        la_covs = la_covs or []
        lk_idx = diac_lk_idx[target_diac]
        pfx_letters = sum(1 for c in prefix_bt_tail if not set(c).issubset(set(SYN_SPACES)))
        nun_bad = set(mid_ywahk if guard_nun_hk else mid_ywa)
        nun_ok = cov_mid_not_ywahk if guard_nun_hk else cov_mid_not_ywa
        for wlen in range(min_len, 13):
            mid_cnt = wlen - pfx_letters - 1
            if mid_cnt < 0:
                continue
            bt1 = [cov_any_mid] * mid_cnt + prefix_bt_tail
            syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt1, [e_main], la_covs, [(0, lk_idx)]))
            if mid_cnt >= 1:
                bt2 = [nun_ok] + [cov_any_mid] * (mid_cnt - 1) + prefix_bt_tail
                syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt2, [e_nun], la_covs, [(0, lk_idx)]))
            elif not set(prefix_bt_tail[0]).intersection(nun_bad):
                syn_fmt3_subtables.append(make_chain_fmt3_subtable(prefix_bt_tail, [e_nun], la_covs, [(0, lk_idx)]))
            if guard_mim:
                if mid_cnt >= 1:
                    bt3 = [cov_mid_not_hkt] + [cov_any_mid] * (mid_cnt - 1) + prefix_bt_tail
                    syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt3, [e_mim], la_covs, [(0, lk_idx)]))
                elif not set(prefix_bt_tail[0]).intersection(set(mid_hkt)):
                    syn_fmt3_subtables.append(make_chain_fmt3_subtable(prefix_bt_tail, [e_mim], la_covs, [(0, lk_idx)]))

    # Family 1: PREP + الـ[decl] -> kasra
    add_syn_family([cov_mid_lam, cov_st_alif, [SP_PREP]], 4, "\u0650", cov_e_noun)
    # Family 2: Attached بالـ / كالـ / للـ (+ و/ف) -> kasra
    add_syn_family([cov_mid_lam, cov_mid_alif, cov_st_bk], 5, "\u0650", cov_e_noun)
    add_syn_family([cov_mid_lam, cov_st_lam], 4, "\u0650", cov_e_noun)
    add_syn_family([cov_mid_lam, cov_mid_alif, cov_mid_bk, cov_st_wf], 6, "\u0650", cov_e_noun)
    add_syn_family([cov_mid_lam, cov_mid_lam, cov_st_wf], 5, "\u0650", cov_e_noun)
    # Family 3: Idafa head: PREP + non-ال[decl_idafa] + space + الـ -> kasra (excludes -ه/-ك/-هم/-كم/-تم/-هن/-كن!)
    add_syn_family([cov_st_non_alif, [SP_PREP]], 3, "\u0650", e_idafa_no_nm, guard_nun_hk=True, guard_mim=True, la_covs=la_al_covs)
    add_syn_family([cov_mid_non_lam, cov_st_alif, [SP_PREP]], 3, "\u0650", e_idafa_no_nm, guard_nun_hk=True, guard_mim=True, la_covs=la_al_covs)
    # Family 4A: إن/أن + sound feminine plural الـ...ات (len 6..12) -> kasra
    for wlen in range(6, 13):
        bt_at = [cov_mid_alif] + [cov_any_mid] * (wlen - 4) + [cov_mid_lam, cov_st_alif, [SP_ACC, SP_AN]]
        syn_fmt3_subtables.append(make_chain_fmt3_subtable(bt_at, [e_teh], [], [(0, diac_lk_idx["\u0650"])]))
    # Family 4B: إن/أن/لكن/لعل/ليت + الـ[decl] -> fatha
    add_syn_family([cov_mid_lam, cov_st_alif, [SP_ACC, SP_AN]], 4, "\u064e", cov_e_noun)
    # Family 5: أن/لن/كي/لكي + [يتنأ]verb (len>=4) -> fatha
    add_syn_family([cov_st_verb, [SP_SUBJ, SP_AN]], 4, "\u064e", e_verb_no_nm, guard_mim=True)
    # Family 6: لم/ولم/فلم + [يتنأ]verb -> kasra before الـ, sukun otherwise
    add_syn_family([cov_st_verb, [SP_JUSS]], 3, "\u0650", e_verb_no_nm, guard_mim=True, la_covs=la_al_covs)
    add_syn_family([cov_st_verb, [SP_JUSS]], 3, "\u0652", e_verb_no_nm, guard_mim=True)

    ccmp_main_indices.append(len(lookups))
    lookups.append(wrap_extension_lookup(syn_fmt3_subtables, flags=IGNORE_MARKS))
    # Step 2S-C: Restore E_SKIP -> E before Pass 3 Lexicon!
    ccmp_main_indices.append(len(lookups))
    lookups.append(make_single_lookup(unskip_map, flags=0))
    print(f"  {'Pass 2S (Syntax Case)':24s}: {len(syn_fmt3_subtables):6,} Fmt3 + {len(b1_subtables)} Fmt2 subtables + {len(sp_tag_rules[1])} space tags")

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
    # PASS 4: Pruned Character N-gram Backoff Cascade [IgnoreMarks] (alias-aware!)
    # ------------------------------------------------------------------
    ng_inp_cls = {}
    ng_ctx_cls = {}
    for i in range(36):
        ng_inp_cls[A[i]] = 1 + i
        ng_ctx_cls[A[i]] = 1 + i
        ng_ctx_cls[DM[i]] = 1 + i
        for k in range(2, max_len_tag + 1):
            ng_inp_cls[L[k][i]] = 37 + i
            ng_ctx_cls[L[k][i]] = 37 + i
            ng_ctx_cls[DL[k][i]] = 37 + i
        ng_inp_cls[E[i]] = 73 + i
        ng_ctx_cls[E[i]] = 73 + i
        ng_ctx_cls[DE[i]] = 73 + i
        ng_inp_cls[L[1][i]] = 109 + i
        ng_ctx_cls[L[1][i]] = 109 + i
        ng_ctx_cls[DSE[i]] = 109 + i
    ng_inp_cls = expand_alias_cls(ng_inp_cls)
    ng_ctx_cls = expand_alias_cls(ng_ctx_cls)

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
    # PASS 5: Standalone shadda reconciliation + duplicate mark collapse + nominal cleanup [flags=0]
    # ------------------------------------------------------------------
    compat_vowels = [m for m in SHADDA_COMPAT_VOWEL_GLYPHS if m in gmap]
    if "uni0651" in gmap and compat_vowels:
        prepend_shadda_idx = len(lookups)
        lookups.append(make_mult_lookup({v: ["uni0651", v] for v in compat_vowels}, flags=0))

        lam_done = [DM[lam_idx]] + [DL[k][lam_idx] for k in range(2, max_len_tag + 1)]
        alif_done = [DM[alif_idx], DE[alif_idx]]
        if "\u0671" in active_aliases:
            alif_done.extend([alias_DM["\u0671"], alias_DE["\u0671"]])

        bt_5a = {"uni0651": 1}
        if "uni064E" in gmap:
            bt_5a["uni064E"] = 2
        for lg in lam_done:
            bt_5a[lg] = 3
        la_5a = {USER_SHADDA_MARK: 1}
        if "uni0670" in gmap:
            la_5a["uni0670"] = 2
        for ag in alif_done:
            la_5a[ag] = 3

        rules_5a = [
            ([1], [], [], []),
            ([2, 1], [], [], []),
            ([], [], [1], [(0, prepend_shadda_idx)]),
            ([3], [], [3, 1], [(0, prepend_shadda_idx)]),
        ]
        if "uni0670" in gmap:
            rules_5a.append(([], [], [2, 1], [(0, prepend_shadda_idx)]))
        st_5a = make_chain_fmt2_subtable(gmap, {v: 1 for v in compat_vowels}, bt_5a, la_5a, {1: rules_5a}, compat_vowels)
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup([st_5a], flags=0))

        lig_map = {v: [([USER_SHADDA_MARK], v), ([v], v)] for v in compat_vowels}
        lig_map["uni0651"] = [([USER_SHADDA_MARK], "uni0651"), (["uni0651"], "uni0651")]
        if "uni0652" in gmap:
            lig_map["uni0652"] = [([USER_SHADDA_MARK], "uni0651"), (["uni0652"], "uni0652")]
        ccmp_main_indices.append(len(lookups))
        lookups.append(make_lig_lookup(lig_map, flags=0))

        drop_alif_shadda_idx = len(lookups)
        lookups.append(make_lig_lookup({ag: [([USER_SHADDA_MARK], ag)] for ag in alif_done}, flags=0))
        bt_la_sh = {"uni0651": 1}
        for v in compat_vowels:
            bt_la_sh[v] = 2
        for lg in lam_done:
            bt_la_sh[lg] = 3
        inp_la_sh = {ag: 1 for ag in alif_done}
        inp_la_sh[USER_SHADDA_MARK] = 2
        st_5b_la = make_chain_fmt2_subtable(
            gmap, inp_la_sh, bt_la_sh, {},
            {1: [
                ([1, 3], [2], [], [(0, drop_alif_shadda_idx)]),
                ([2, 1, 3], [2], [], [(0, drop_alif_shadda_idx)]),
                ([2, 2, 1, 3], [2], [], [(0, drop_alif_shadda_idx)]),
            ]},
            alif_done,
        )
        ccmp_main_indices.append(len(lookups))
        lookups.append(wrap_extension_lookup([st_5b_la], flags=0))

        if HAS_TATWEEL:
            drop_tat_shadda_idx = len(lookups)
            lookups.append(make_lig_lookup({TATWEEL_MARK: [([USER_SHADDA_MARK], TATWEEL_MARK)]}, flags=0))
            bt_tat = {"uni0651": 1}
            for v in compat_vowels:
                bt_tat[v] = 2
            st_5b_tat = make_chain_fmt2_subtable(
                gmap, {TATWEEL_MARK: 1, USER_SHADDA_MARK: 2}, bt_tat, {},
                {1: [
                    ([1], [2], [], [(0, drop_tat_shadda_idx)]),
                    ([2, 1], [2], [], [(0, drop_tat_shadda_idx)]),
                    ([2, 2, 1], [2], [], [(0, drop_tat_shadda_idx)]),
                ]},
                [TATWEEL_MARK],
            )
            ccmp_main_indices.append(len(lookups))
            lookups.append(wrap_extension_lookup([st_5b_tat], flags=0))

    cleanup_map = {}
    for i in range(36):
        for g in (E[i], DM[i], DE[i], DSE[i]):
            cleanup_map[g] = A[i]
        for k in range(1, max_len_tag + 1):
            cleanup_map[L[k][i]] = A[i]
        for k in range(2, max_len_tag + 1):
            cleanup_map[DL[k][i]] = A[i]
    for ach in active_aliases:
        nom = alias_nom[ach]
        for g in (alias_E[ach], alias_DM[ach], alias_DE[ach], alias_DSE[ach]):
            cleanup_map[g] = nom
        for k in range(1, max_len_tag + 1):
            cleanup_map[alias_L[ach][k]] = nom
        for k in range(2, max_len_tag + 1):
            cleanup_map[alias_DL[ach][k]] = nom
    space_target = space_glyphs[0] if space_glyphs else "space"
    for sp_g in SYN_SPACES:
        cleanup_map[sp_g] = space_target
    if HAS_TATWEEL:
        cleanup_map[TATWEEL_MARK] = TATWEEL_NOMINAL
    if "uni0651" in gmap:
        cleanup_map[USER_SHADDA_MARK] = "uni0651"
    if active_waqf_marks and space_glyphs:
        cleanup_map[WAQF_SPACE_MARK] = space_target
    for nom_g, tmp_g in active_waqf_symbols.items():
        cleanup_map[tmp_g] = nom_g

    ccmp_main_indices.append(len(lookups))
    lookups.append(make_single_lookup(cleanup_map, flags=0))

    # Prepend our lookups to base font's GSUB table
    gsub = font["GSUB"].table
    offset = len(lookups)
    shift_gsub_lookups(gsub, offset)
    gsub.LookupList.Lookup = lookups + gsub.LookupList.Lookup

    for fr in gsub.FeatureList.FeatureRecord:
        if fr.FeatureTag == "ccmp":
            fr.Feature.LookupListIndex = ccmp_main_indices + fr.Feature.LookupListIndex
            fr.Feature.LookupCount = len(fr.Feature.LookupListIndex)

    # ------------------------------------------------------------------
    # Stylistic Sets (after rlig & calt):
    #   ss01: Internal Vowels Only (0% punctuation/digit leaks; preserves Lam-Alif & kashida)
    #   ss02: Hide ALL harakat including dagger alif (preserving hamza on أ/إ)
    # ------------------------------------------------------------------
    gdef_classes = font["GDEF"].table.GlyphClassDef.classDefs
    arabic_letter_bases = discover_arabic_letter_glyphs(font)

    strip_to_blank = [
        g for g in (
            "uni064B", "uni064C", "uni064C.sixNine", "uni064D", "uni064D.lowered",
            "uni064E", "uni064E06E2", "uni064F", "uni064F.short", "uni064F.filled",
            "uni064F06E2", "uni064F06E2.short", "uni0650", "uni0650.lowered",
            "uni065006E2", "uni065006ED", "uni0652", "uni0652.downOpen", "uni0652.leftOpen",
        )
        if g in gmap
    ]
    strip_to_shadda = [
        g for g in (
            "uni0651064B", "uni0651064C", "uni0651064C.sixNine", "uni0651064D",
            "uni0651064E", "uni0651064F", "uni0651064F.short", "uni0651064F.filled", "uni06510650",
        )
        if g in gmap
    ]
    strip_to_hamza = [
        g for g in ("uni0654064E", "uni0654064F", "uni0654064F.short", "uni0654064F.filled")
        if g in gmap
    ]
    keep_ss01_hide_ss02 = [
        g for g in ("uni0651", "uni0670", "uni0670.large", "uni0670.isol", "uni0670.lellah", "uni06510670")
        if g in gmap
    ]

    ss01_strip_map = {g: BLANK_MARK for g in strip_to_blank}
    for g in strip_to_shadda:
        if "uni0651" in gmap:
            ss01_strip_map[g] = "uni0651"
    for g in strip_to_hamza:
        if "uni0654" in gmap:
            ss01_strip_map[g] = "uni0654"
    ss01_sub_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(make_single_lookup(ss01_strip_map, flags=0))

    hamza_vowel_set = set(strip_to_hamza)
    ss01_inp = {g: (2 if g in hamza_vowel_set else 1) for g in ss01_strip_map}
    lam_alif_ligs = [
        g for g in order
        if g.startswith(("uni06440627", "uniFEFB", "uniFEFC")) and gdef_classes.get(g, 1) in (1, 2)
    ]
    ss01_bt = {g: 1 for g in lam_alif_ligs}
    ss01_la = {g: 1 for g in arabic_letter_bases}
    transparent_marks_and_stretchers = [
        g for g in order
        if not _is_temp_tashkeel_glyph(g)
        and (gdef_classes.get(g) == 3 or g == "uni0640" or g.startswith("uni0640.") or "kashida" in g.lower())
    ]
    for m in transparent_marks_and_stretchers:
        if m in gmap and m not in ss01_la:
            ss01_la[m] = 2

    base_keep_and_strip = [
        ([], [], [1], []),
        ([], [], [2, 1], []),
        ([], [], [2, 2, 1], []),
        ([], [], [2, 2, 2, 1], []),
        ([], [], [], [(0, ss01_sub_idx)]),
    ]
    ss01_rules = {1: ([([1], [], [], [])] + base_keep_and_strip) if ss01_bt else list(base_keep_and_strip)}
    if any(v == 2 for v in ss01_inp.values()):
        ss01_rules[2] = list(base_keep_and_strip)

    st_ss01 = make_chain_fmt2_subtable(gmap, ss01_inp, ss01_bt, ss01_la, ss01_rules, list(ss01_strip_map.keys()))
    ss01_main_idx = len(gsub.LookupList.Lookup)
    gsub.LookupList.Lookup.append(wrap_extension_lookup([st_ss01], flags=0))

    ss02_map = {g: BLANK_MARK for g in strip_to_blank + strip_to_shadda + keep_ss01_hide_ss02}
    for g in strip_to_hamza:
        if "uni0654" in gmap:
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
    set_font_metadata(font, family=family)

    if "DSIG" in font:
        del font["DSIG"]

    num_glyphs = len(font.getGlyphOrder())
    num_lookups = len(gsub.LookupList.Lookup)

    out_ttf.parent.mkdir(parents=True, exist_ok=True)
    font.flavor = None
    font.save(out_ttf)
    ttf_kb = out_ttf.stat().st_size / 1024

    # Free heavy Python GSUB AST before WOFF2 Brotli compression
    font.close()
    del font, gsub, lookups
    gc.collect()

    w2_str = ""
    if out_woff2 is not None:
        out_woff2.parent.mkdir(parents=True, exist_ok=True)
        woff2.compress(str(out_ttf), str(out_woff2))
        woff2_kb = out_woff2.stat().st_size / 1024
        w2_str = f" and {out_woff2.name} ({woff2_kb:,.1f} KB)"

    print(
        f"Built {out_ttf.name} ({ttf_kb:,.1f} KB){w2_str} "
        f"with {num_glyphs:,} glyphs, {num_lookups} GSUB lookups in {time.time() - t0:.1f}s!"
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=Path, default=Path("data/msa5m_train.txt"))
    ap.add_argument("--tash-backoff", type=Path, default=Path("../tashkeel-font/data/train.txt"))
    ap.add_argument("--quran", type=Path, default=Path("data/quran_imlaei_6236.tsv"))
    ap.add_argument("--base-font", type=Path, default=Path("base/Kitab-Regular.woff2"))
    ap.add_argument("--out-ttf", type=Path, default=Path("dist/TashkeelKitab.ttf"))
    ap.add_argument("--out-woff2", type=Path, default=Path("dist/TashkeelKitab.woff2"))
    ap.add_argument("--family", type=str, default="Tashkeel Kitab")
    ap.add_argument("--max-len-tag", type=int, default=9, help="Max explicit word-length GSUB tag (9..14)")
    ap.add_argument("--lex-k", type=int, default=180000)
    ap.add_argument("--backoff-lex-k", type=int, default=25000)
    ap.add_argument("--prev-bi", type=int, default=35000)
    ap.add_argument("--next-bi", type=int, default=22000)
    ap.add_argument("--backoff-prev-bi", type=int, default=4000)
    ap.add_argument("--backoff-next-bi", type=int, default=2000)
    ap.add_argument("--char-min-gain", type=int, default=4)
    ap.add_argument("--char-tiebreak", action=argparse.BooleanOptionalAction, default=True,
                    help="Break lexicon frequency ties using character n-gram predictions (default: on)")
    ap.add_argument("--quran-fragments", action=argparse.BooleanOptionalAction, default=True,
                    help="Add Quran 2-word fallback rules so partial ayat keep the Quran's vocalization (default: on)")
    ap.add_argument("--cache", type=Path, default=Path("data/model_cache_5m.pkl"))
    ap.add_argument("--retrain", action="store_true")
    args = ap.parse_args()

    cache_key = (
        "v2.2", str(args.train), str(args.tash_backoff), str(args.quran),
        args.lex_k, args.backoff_lex_k, args.prev_bi, args.next_bi,
        args.backoff_prev_bi, args.backoff_next_bi, args.char_min_gain,
    )
    if args.char_tiebreak:
        cache_key += ("char_tiebreak",)
    if args.quran_fragments:
        cache_key += ("quran_fragments",)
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
            quran_fragments=args.quran_fragments,
        )
        args.cache.parent.mkdir(parents=True, exist_ok=True)
        with args.cache.open("wb") as f:
            pickle.dump({"key": cache_key, "model": model}, f)
    compile_font(
        args.base_font,
        model,
        args.out_ttf,
        args.out_woff2,
        family=args.family,
        max_len_tag=args.max_len_tag,
    )


if __name__ == "__main__":
    main()
