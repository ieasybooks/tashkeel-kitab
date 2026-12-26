# Tashkeel Kitab (v2.1)

**English** | [العربية](README.ar.md)

**Live Modern Standard Arabic & 100% exact 6,236-ayah Quran diacritization inside an OpenType font file — zero JavaScript, zero server, zero text mutation.**

- **Live playground & downloads:** [tashkeel-kitab.ieasybooks.com](https://tashkeel-kitab.ieasybooks.com/)
- **Desktop font:** [TashkeelKitab.ttf](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.ttf) (`10.07 MB`)
- **Web font:** [TashkeelKitab.woff2](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2) (`1.73 MB`)

Type plain undiacritized Arabic or any Quranic verse anywhere you can load a font — `<textarea>`, web pages, or desktop editors — and harakat + dagger alif (`ٰ`) appear live via **290,079 compiled OpenType `GSUB` rules** prepended before [Kitab](https://ieasybooks.com)'s native Arabic joining, ligatures (`لا` / `الله`), and `GPOS` mark positioning. Any haraka you type manually is preserved untouched while the font still matches the rest of the word, and copying the text leaves clean undiacritized Arabic on your clipboard.

## Verified HarfBuzz Accuracy (v2.1)

Evaluated end-to-end by shaping raw undiacritized text directly through real HarfBuzz (`uharfbuzz`) using `dist/TashkeelKitab.ttf` on:
1. **All 6,236 Quran ayat** (standard keyboard Imla'i spelling, 8 harakat + dagger alif `ٰ`)
2. **5M-word MSA held-out test set** (`250,043` words / `8,540` segments, split strictly by document `split_group`)
3. **Fadel et al. Tashkeela `test.txt`** (`107,291` classical words, 8-mark comparison)

| Benchmark | Full Char Acc *(incl. no-diac)* | No-Case Char Acc *(incl. no-diac)* | Full Word Acc | No-Case Word Acc | Speed |
|---|---:|---:|---:|---:|---:|
| **All 6,236 Quran Ayat** (`77,800` words / `330,709` chars) | **100.00%** | **100.00%** | **100.00%** *(6,236/6,236 ayat)* | **100.00%** | `1.21 ms/ayah` (`10,288 w/s`) |
| **5M MSA Held-Out Test** (`250,043` words) | **93.76%** *(DER 6.24%)* | **96.93%** *(DER 3.07%)* | **77.85%** | **92.26%** | `3.94 ms/seg` (`7,429 w/s`) |
| **Tashkeela Held-Out Test** (`107,291` words) | **90.51%** | **93.99%** | **72.90%** | **87.16%** | `4.74 ms/seg` (`9,063 w/s`) |

- **Longest Quran verse (Ayat al-Dayn, 2:282 — 129 words):** shapes in **`9.62 ms`** with zero HarfBuzz ops cutoffs.
- **Font stats:** `1.73 MB` WOFF2 · `10.07 MB` TTF · `2,210` glyphs · `137` GSUB lookups · `290,079` compiled rules · `18` diacritic classes (standard 8 harakat + shadda combos + `U+0670` dagger alif).

## Usage in CSS

```css
@font-face {
  font-family: "Tashkeel Kitab";
  src: url("https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2?v=2.1") format("woff2");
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
- **`ss01` (`font-feature-settings: "ss01" 1`):** Internal vowels only — hides word-final case endings while keeping shadda and dagger alif (`ٰ`)
- **`ss02` (`font-feature-settings: "ss02" 1`):** Hide all harakat including dagger alif (preserves hamzas on `أ`/`إ`)
- **`COLR` / `CPAL` (`font-palette`):** Built-in color palettes for writing-aid blue (`0`), black ink (`1`), dark-mode white (`2`), warm amber (`3`), and emerald (`4`)

## Architecture

1. **Pass 0–1 (Word Boundaries & Length-Preserving Manual-Mark Guard):** Tags word starts (`L1..L9`) and ends (`E`), and locks any letter followed by a user-typed Unicode haraka into `DL2..DL9`/`DM`/`DE` so partially vocalized words (e.g., `بِسم`, `كُتِب`) still trigger full lexicon/Quran rules on the remaining letters.
2. **Pass 2Q (`23,703` Exact Quran Rules):** Four priority tiers (`52` long/disambiguators → `23,427` 3-word left-first `(2,0)/(1,1)/(0,2)` → `209` 2-word ayat → `15` standalone 1-word ayat after bigrams) covering all 6,236 Imla'i ayat at 100.00% without interfering with surrounding MSA prose.
3. **Pass 2A/2B (`63,000` Word Bigrams):** `39,000` prev-word + `24,000` next-word contextual bigrams from 5M MSA + Tashkeela OOV backoff.
4. **Pass 2S (`193` Format 3 Syntactic Case Rules + `109` Particle Tags):** General Arabic grammar rules for prepositions + `الـ`, attached `بالـ/للـ/كالـ`, idafa heads, `إن/أن/لكن`, `أن/لن/كي`, and `لم` (including `التقاء الساكنين`) that generalize to unseen OOV words.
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

When two vocalizations of a word are equally frequent, the lexicon keeps the one that agrees most with the character model. Pass `--no-char-tiebreak` to keep the first one seen instead.

Build the website locally:

```sh
bun install
bun run build
```

## License

Code and site: MIT. Font outlines (`TashkeelKitab.ttf` / `.woff2`, `Kitab-Regular.woff2`, IBM Plex UI fonts): SIL Open Font License 1.1. A project of [iEasyBooks](https://ieasybooks.com) — sister font to [Poetry Kitab](https://poetry-kitab.ieasybooks.com/).
