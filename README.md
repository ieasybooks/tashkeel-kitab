# Tashkeel Kitab

**Live Arabic diacritization inside an OpenType font file — zero JavaScript, zero server, zero text mutation.**

- **Live playground & downloads:** [tashkeel-kitab.ieasybooks.com](https://tashkeel-kitab.ieasybooks.com/)
- **Desktop font:** [TashkeelKitab.ttf](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.ttf) (`2.82 MB`)
- **Web font:** [TashkeelKitab.woff2](https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2) (`597 KB`)

Type plain undiacritized Arabic anywhere you can load a font — `<textarea>`, web pages, or desktop editors — and harakat appear live via **99,452 compiled OpenType `GSUB` rules** prepended before [Kitab](https://ieasybooks.com)'s native Arabic joining, ligatures (`لا` / `الله`), and `GPOS` mark positioning. Any haraka you type manually is preserved untouched, and copying the text leaves clean undiacritized Arabic on your clipboard.

## Verified HarfBuzz Accuracy (`test.txt`)

Evaluated end-to-end by shaping raw undiacritized text from the official Fadel et al. (ICCAIS 2019) held-out Tashkeela `test.txt` split (**2,500 sentences / 107,291 words**) directly through real HarfBuzz (`uharfbuzz`) using `dist/TashkeelKitab.ttf`:

| Metric | With case ending *(incl. no-diacritic)* | Without case ending *(incl. no-diacritic)* | With case ending *(excl. no-diacritic)* | Without case ending *(excl. no-diacritic)* |
|---|---:|---:|---:|---:|
| **Character Accuracy** | **93.42%** | **96.02%** | **92.21%** | **95.38%** |
| **DER** | 6.58% | 3.98% | 7.79% | 4.62% |
| **WER** | 18.85% | 8.29% | 18.66% | 8.20% |
| **Exact Word Accuracy** | 81.15% | 91.71% | 81.34% | 91.80% |

- **Shaping speed:** `5.32 ms/sentence` (~`8,060 words/sec`, ~`39,910 chars/sec` on CPU in HarfBuzz)
- **Font stats:** `597 KB` WOFF2 · `2.82 MB` TTF · `1,953` glyphs · `123` GSUB lookups · `99,452` compiled rules

## Usage in CSS

```css
@font-face {
  font-family: "Tashkeel Kitab";
  src: url("https://tashkeel-kitab.ieasybooks.com/TashkeelKitab.woff2") format("woff2");
  font-display: swap;
}

@font-palette-values --aid-blue {
  font-family: "Tashkeel Kitab";
  base-palette: 0; /* 0: Blue, 1: Black Ink, 2: White Ink, 3: Amber, 4: Emerald */
}

.arabic-editor {
  font-family: "Tashkeel Kitab", serif;
  font-palette: --aid-blue;
  /* Optional: internal vowels only (96.02% accuracy, hides case endings while keeping shadda) */
  /* font-feature-settings: "ss01" 1; */
}
```

### OpenType Features
- **Default (`ccmp`):** Full live auto-diacritization (contextual bigrams + pruned lexicon + character 1–5-gram backoff)
- **`ss01` (`font-feature-settings: "ss01" 1`):** Internal vowels only — hides word-final case endings while keeping shadda
- **`ss02` (`font-feature-settings: "ss02" 1`):** Hide all harakat
- **`COLR` / `CPAL` (`font-palette`):** Built-in color palettes for writing-aid blue (`0`), black ink (`1`), dark-mode white (`2`), warm amber (`3`), and emerald (`4`)

## Architecture

1. **Pass 0–1 (Word Boundaries & Manual-Mark Guard):** Tags word starts with exact length (`L1..L9`) and word ends (`E`), and locks any letter already followed by a user-typed Unicode haraka.
2. **Pass 2 (`16,176` Word Bigrams):** `10,377` prev-word + `5,799` next-word high-gain pairs disambiguate homographs (`مَنْ` vs `مِنْ`) and local case/mood (`يَكْتُبُ` / `أَنْ يَكْتُبَ` / `لَمْ يَكْتُبْ`; `قَالَ اللَّهُ` / `إِنَّ اللَّهَ` / `بِسْمِ اللَّهِ`).
3. **Pass 3 (`43,216` Redundancy-Pruned Lexicon):** Extracted from the top 70,000 words — stores only positions that differ from the character model.
4. **Pass 4 (`40,060` Boundary-Aware Character 1–5-grams):** Hierarchical backoff cascade for unseen OOV words + Arabic phonological safeguards.
5. **Pass 5 + Native Kitab Shaping:** Reverts temporary state glyphs before Kitab's own `ccmp`/`init`/`medi`/`fina`/`rlig` and `GPOS` `mark`/`mkmk` anchors.

## Rebuild & Evaluate

Download the Fadel et al. Tashkeela benchmark splits (`train.txt`, `val.txt`, `test.txt`) from [AliOsm/arabic-text-diacritization](https://github.com/AliOsm/arabic-text-diacritization) into `data/`, then run:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python "fonttools[woff]" uharfbuzz brotli
.venv/bin/python scripts/build_font.py --lex-k 70000 --prev-bi 18000 --next-bi 7000 --char-min-gain 4
.venv/bin/python scripts/eval_font.py
```

Build the website locally:

```sh
bun install
bun run build
```

## License

Code and site: MIT. Font outlines (`TashkeelKitab.ttf` / `.woff2`, `Kitab-Regular.woff2`, IBM Plex UI fonts): SIL Open Font License 1.1. A project of [iEasyBooks](https://ieasybooks.com).
