# Ahlulbayt and classical Arabic phrase model

The included `ahlulbayt.bin` contains 209,102 learned three- and five-word contexts. The optional Python preprocessor uses them to resolve uncertain Shakkelha predictions. Its output is explicitly marked Arabic text for display with a regular Arabic font. The standalone OpenType font remains unchanged.

## Use the trained model

From scripts/literary with Python 3.12, download the fixed Shakkelha base model once. The loader verifies its checksum. No book downloads or training are needed for inference.

```sh
python -m pip install -r requirements.txt
curl -fL https://github.com/ieasybooks/tashkeel-rs/releases/download/models-v1/shakkelha_normalized_big_avg20_sigmoid.onnx -o shakkelha.onnx
python diacritize.py shakkelha.onnx --lexicon ahlulbayt.bin < input.txt > output.txt
```

Use UTF-8 text. Omit `--lexicon ahlulbayt.bin` to run Shakkelha alone.

The model sees whitespace-separated Arabic words. Input punctuation and other text are restored in place. Each line is processed separately, with long lines grouped at word boundaries. Existing marks on a letter override its prediction. Proofread quotations, names, poetry and case endings against your chosen edition. This tool has no verified Quran mode.

## Reproduce training and evaluation

Install the repository evaluation dependencies first. Review the source terms before downloading. Each source file is checked against sources.sha256. The binary stores the first 16 bytes of the SHA-256 digest of each normalized context followed by a two-byte big-endian length and one mark class per center-word letter. See phrase_model.py and shakkelha.json.

```sh
python -m unittest
python sources.py ../../data/books
python train.py ../../data/books ../../data/rebuilt.bin ../../data/reserved.json
cmp ahlulbayt.bin ../../data/rebuilt.bin
python benchmark.py shakkelha.onnx ahlulbayt.bin ../../data/reserved.json
python benchmark.py shakkelha.onnx ahlulbayt.bin ../../data/test.txt
```

Use the [Fadel test split](https://github.com/AliOsm/arabic-text-diacritization/tree/e083579c03e489936200b69d792fd426bb576743/dataset) for test.txt. Benchmark input is stripped with the project's eval_font parser, including removal of punctuation. Compare all words including final case, ignoring dagger alif. No HarfBuzz shaping is involved in neural scores.

## Sources and method

- [Shakkelha](https://github.com/AliOsm/shakkelha) normalized big averaged-20 sigmoid weights and vocabulary via [tashkeel-rs](https://github.com/ieasybooks/tashkeel-rs/tree/27b52f62b0e48b8dc2aa3f44786f85342a6dd113). The model loader verifies the ONNX checksum. See Shakkelha-MIT.
- [Nahj al-Balagha](https://github.com/WWGTX/NahjulBalaghah) sermons, letters and sayings attributed to Imam Ali. This collection does not cover every work attributed to him.
- [Al-Sahifa al-Sajjadiyya](https://github.com/OpenShiaLib/al-sahifa-al-sajjadiya) and [Mafatih al-Jinan](https://github.com/OpenShiaLib/mafatih-al-jinan), selected Arabic paragraph blocks after introductory material.
- [Seven Muallaqat](https://github.com/k3at/muallaqat) from Wikisource via k3at.
- [Diyaa app](https://github.com/alyassin900/diyaa), 27 general prayer files. Coverage of the printed Diya al-Salihin is unverified.

Training leaves pretrained weights fixed. A deterministic hash reserves roughly 10% of unique normalized passages. Exact duplicate passages are counted once. The dictionary stores consistent center-word marks for three- and five-word windows. A five-word match takes priority. A mark can change only when the neural winner has probability below 0.85 and the dictionary alternative has at least 0.08. These thresholds are experimental.

Literary scores measure agreement on a filtered subset with explicit marks, allowing unmarked long-vowel letters. Editions vary in spelling and completeness. Automated filtering cannot separate all commentary or guarantee correct labels. Related phrases can occur across splits. Overlap with the pretrained model's corpus is unknown.

## Measured results

The phrase dictionary contained 209,102 contexts. Repeating training on the same checked source files reproduced it byte for byte.

| Sample | Words | Shakkelha only | With dictionary |
|---|---:|---:|---:|
| Fadel validation | 102,479 | 94.7267% | 94.7238% |
| Fadel test | 107,291 | 94.7871% | 94.7861% |
| Reserved literary words, filtered | 14,478 | 67.30% | 69.24% |

On the Fadel test the dictionary changed 20 predictions and reduced the total correct by one. On the filtered literary sample it added 281 correct words. These measurements apply to this preprocessor. They do not measure the standalone font.
