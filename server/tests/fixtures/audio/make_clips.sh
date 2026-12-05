#!/bin/sh
set -eu
cd "$(dirname "$0")"
clip() {
  say -v Lekha -r "$2" -o "$1.aiff" "$3"
  afconvert -f WAVE -d LEI16@8000 -c 1 "$1.aiff" "$1.wav"
  uv run --project ../../.. python - "$1" <<'PY'
import audioop, sys, wave

name = sys.argv[1]
with wave.open(f"{name}.wav") as reader:
    ulaw = audioop.lin2ulaw(reader.readframes(reader.getnframes()), 2)
open(f"{name}.ulaw", "wb").write(ulaw + b"\xff" * (-len(ulaw) % 160))
PY
  rm "$1.aiff" "$1.wav"
}
clip haan 175 "हाँ"
clip ji 175 "जी"
clip theek_hai 175 "ठीक है"
clip haan_bataiye 175 "हाँ बताइए"
clip ruko_ruko 175 "रुको रुको, एक मिनट"
clip long_question 140 "नहीं नहीं, रुकिए, मुझे आपसे कुछ और पूछना है"
