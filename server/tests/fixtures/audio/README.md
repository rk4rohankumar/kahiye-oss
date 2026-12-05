# Synthetic hi-IN caller clips

Raw μ-law, 8 kHz, mono, padded to whole 20 ms Plivo frames (160 bytes). The conversation and fake-Plivo
suites feed them to `FakeMedia` as caller audio, and `FakeSTT` segments them by energy.

| File | Text | Seconds |
|---|---|---|
| `haan.ulaw` | हाँ | 0.48 |
| `ji.ulaw` | जी | 0.48 |
| `theek_hai.ulaw` | ठीक है | 0.70 |
| `haan_bataiye.ulaw` | हाँ बताइए | 0.98 |
| `ruko_ruko.ulaw` | रुको रुको, एक मिनट | 1.78 |
| `long_question.ulaw` | नहीं नहीं, रुकिए, मुझे आपसे कुछ और पूछना है | 4.04 |

They are macOS text-to-speech (`say -v Lekha`), made by `./make_clips.sh` on a Mac; no real voice is
committed. CI uses the committed bytes, so rerunning the script is only needed to change a clip.
