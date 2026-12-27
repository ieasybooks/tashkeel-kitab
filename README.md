# Tashkeel Kitab (v2.2)

**English** | [العربية](README.ar.md)

**Live Modern Standard Arabic & 100% exact 6,236-ayah Quran diacritization inside an OpenType font file — zero JavaScript, zero server, zero text mutation.**

- **Live playground & downloads:** [tashkeel-kitab.ieasybooks.com](https://tashkeel-kitab.ieasybooks.com/)
- **Desktop font:** [TashkeelKitab.ttf](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.ttf) (`10.50 MB`)
- **Web font:** [TashkeelKitab.woff2](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2) (`1.79 MB`)

Type plain undiacritized Arabic or any Quranic verse anywhere you can load a font — `<textarea>`, web pages, or desktop editors — and harakat + dagger alif (`ٰ`) appear live via **302,656 compiled OpenType `GSUB` rules** prepended before [Kitab](https://ieasybooks.com)'s native Arabic joining, ligatures (`لا` / `الله`), and `GPOS` mark positioning. Any haraka you type manually is preserved untouched while the font still matches the rest of the word, and copying the text leaves clean undiacritized Arabic on your clipboard.

## Verified HarfBuzz Accuracy (v2.2)

Evaluated end-to-end by shaping raw undiacritized text directly through real HarfBuzz (`uharfbuzz`) using `dist/TashkeelKitab.ttf` on:
1. **All 6,236 Quran ayat** (standard keyboard Imla'i spelling, 8 harakat + dagger alif `ٰ`)
2. **5M-word MSA held-out test set** (`250,043` words / `8,540` segments, split strictly by document `split_group`)
3. **Fadel et al. Tashkeela `test.txt`** (`107,291` classical words, 8-mark comparison)

| Benchmark | Full Char Acc *(incl. no-diac)* | No-Case Char Acc *(incl. no-diac)* | Full Word Acc | No-Case Word Acc | Speed |
|---|---:|---:|---:|---:|---:|
| **All 6,236 Quran Ayat** (`77,800` words / `330,709` chars) | **100.00%** | **100.00%** | **100.00%** *(6,236/6,236 ayat)* | **100.00%** | `1.34 ms/ayah` (`9,341 w/s`) |
| **5M MSA Held-Out Test** (`250,043` words) | **93.89%** *(DER 6.11%)* | **96.93%** *(DER 3.07%)* | **78.40%** | **92.26%** | `4.18 ms/seg` (`7,006 w/s`) |
| **Tashkeela Held-Out Test** (`107,291` words) | **90.50%** | **94.03%** | **72.71%** | **87.25%** | `4.88 ms/seg` (`8,804 w/s`) |

- **Quran excerpts typed on their own:** every 3-word span of a longer ayah (`64,958` excerpts), shaped without the words around it, comes out **81.58%** exact (v2.1: 45.61%), with **93.18%** of words right.
- **Quran text with pause marks:** with Tanzil's pause marks (`ۖ ۗ ۚ ۛ ۜ`) left in the 2,607 ayat that have them, all 6,236 ayat stay **100.00%** exact (v2.1: 71.94%).
- **Longest Quran verse (Ayat al-Dayn, 2:282 — 129 words):** shapes in **`10.66 ms`** with zero HarfBuzz ops cutoffs.
- **Font stats:** `1.79 MB` WOFF2 · `10.50 MB` TTF · `2,325` glyphs · `152` GSUB lookups · `302,656` compiled rules · `18` diacritic classes (standard 8 harakat + shadda combos + `U+0670` dagger alif).

## Usage in CSS

```css
@font-face {
  font-family: "Tashkeel Kitab";
  src: url("https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2?v=2.2") format("woff2");
  font-display: swap;
}

@font-palette-values --aid-blue {
  font-family: "Tashkeel Kitab";
  base-palette: 0; /* 0: Blue, 1: Black Ink, 2: White Ink, 3: Amber, 4: Emerald */
}

.arabic-editor {
  font-family: "Tashkeel Kitab", serif;
  font-palette: --aid-blue;
  /* Optional: internal vowels only (96.93% MSA accuracy, keeps shadda & dagger alif) */
  /* font-feature-settings: "ss01" 1; */
}
```

### OpenType Features
- **Default (`ccmp`):** Full live auto-diacritization (5M MSA + 100% 6,236-ayah Quran + general Arabic syntactic case rules)
- **`ss01` (`font-feature-settings: "ss01" 1`):** Internal vowels only — hides word-final case endings (also before punctuation and digits) while keeping shadda and dagger alif (`ٰ`)
- **`ss02` (`font-feature-settings: "ss02" 1`):** Hide all harakat including dagger alif (preserves hamzas on `أ`/`إ`)
- **`COLR` / `CPAL` (`font-palette`):** Built-in color palettes for writing-aid blue (`0`), black ink (`1`), dark-mode white (`2`), warm amber (`3`), and emerald (`4`). On `أَ`/`أُ` the hamza stays in text ink and only the vowel takes the palette color.
- **Input it understands:** tatweel (`الرحمـن`), Alif Wasla (`ٱ`), Persian `ی`/`ک`, Quranic pause marks between words, and a shadda typed without its vowel (`إنّ`, `محمّد`) all get vocalized correctly.

## Architecture

1. **Pass 0–1 (Word Boundaries & Length-Preserving Manual-Mark Guard):** Hides tatweel and Quranic pause marks (with their extra spaces) so they don't split words, tags word starts (`L1..L9`) and ends (`E`), and locks any letter followed by a user-typed Unicode haraka into `DL2..DL9`/`DM`/`DE` so partially vocalized words (e.g., `بِسم`, `كُتِب`) still trigger full lexicon/Quran rules on the remaining letters. A shadda typed alone still gets its vowel.
2. **Pass 2Q (`4,324` Exact Quran Rules):** Four priority tiers (`52` long/disambiguators → `4,234` 3-word left-first `(2,0)/(1,1)/(0,2)` → `23` 2-word ayat → `15` standalone 1-word ayat after bigrams), built on top of the Quran fragment bigrams below, covering all 6,236 Imla'i ayat at 100.00% without interfering with surrounding MSA prose.
3. **Pass 2A/2B (`92,081` Word Bigrams):** `39,000` prev-word + `24,000` next-word contextual bigrams from 5M MSA + Tashkeela OOV backoff, plus `29,081` Quran fragment bigrams (`14,927` prev + `14,154` next). A Quran word pair becomes a fragment bigram only if it reads the same in every ayah and the MSA/Tashkeela training text never reads it differently, so a few words of an ayah typed on their own still get the Quran's vocalization.
4. **Pass 2S (`3,068` Syntactic Case Rules + `109` Particle Tags):** General Arabic grammar rules for prepositions + `الـ`, attached `بالـ/للـ/كالـ`, idafa heads, `إن/أن/لكن` (sound feminine plurals take kasra), `أن/لن/كي`, and `لم` that generalize to unseen OOV words. Guards keep indeclinable words (`ذلك`, `حيث`) and pronoun suffixes untouched; `التقاء الساكنين` before `الـ` gives `مِنَ`/`عَنِ`; diptote names take fatha after prepositions (`في مكةَ`); and geminate/nisba nouns keep their final shadda (`الْحَقِّ`, `النَّبِيِّ`).
5. **Pass 3 (`122,342` Redundancy-Pruned Lexicon):** Extracted from the top 180,000 MSA words + 25,000 Tashkeela OOV words — stores only positions differing from the character model.
6. **Pass 4–5 (`80,732` Boundary-Aware Character 1–5-grams + Cleanup + Native Kitab Shaping):** Hierarchical backoff cascade for unseen words, followed by cleanup into Kitab's untouched `ccmp`/`init`/`medi`/`fina`/`rlig` and `GPOS` anchors.

## Rebuild & Evaluate

Place local training text splits (`data/msa5m_train.txt`, `data/msa5m_test.txt`, `data/quran_imlaei_6236.tsv`, optional Tashkeela backoff) in `data/` (gitignored), then run:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python "fonttools[woff]" uharfbuzz brotli
.venv/bin/python scripts/build_font.py
.venv/bin/python scripts/eval_font.py
```

When two vocalizations of a word are equally frequent, the lexicon keeps the one that agrees most with the character model. Pass `--no-char-tiebreak` to keep the first one seen instead. Pass `--no-quran-fragments` to leave out the Quran fragment bigrams.

A fast OpenType regression suite (a few seconds, no datasets needed) compiles a tiny test font from `base/Kitab-Regular.woff2` and checks `ss01`/`ss02`, tatweel, Alif Wasla, pause marks, partial vocalization, and Pass 2S parity:

```sh
.venv/bin/python scripts/test_opentype_fixes.py
```

Build the website locally:

```sh
bun install
bun run build
```

## License

Code and site: MIT. Font outlines (`TashkeelKitab.ttf` / `.woff2`, `Kitab-Regular.woff2`, IBM Plex UI fonts): SIL Open Font License 1.1. A project of [iEasyBooks](https://ieasybooks.com) — sister font to [Poetry Kitab](https://poetry-kitab.ieasybooks.com/).
