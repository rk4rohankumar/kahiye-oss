import re
import string
import unicodedata
from collections.abc import Iterable
from functools import cache

from kahiye.compiler.texts import load_platform_texts
from kahiye.contracts import Locale

NUQTA = "\u093c"
SEPARATORS = str.maketrans(dict.fromkeys(string.punctuation.replace("'", "") + "\u0964\u0965", " ") | {"\u2019": "'"})
LOOSE_QUOTES = re.compile(r"(?<!\S)'+|'+(?!\S)")


def _clean(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", text).casefold().replace(NUQTA, "").translate(SEPARATORS)
    return LOOSE_QUOTES.sub(" ", text).split()


@cache
def _loanwords(locale: Locale | None) -> dict[str, str]:
    texts = load_platform_texts().locales.get(locale) if locale else None
    if texts is None:
        return {}
    return {" ".join(_clean(latin)): " ".join(_clean(native)) for latin, native in texts.loanwords.items()}


def normalise(text: str, locale: Locale | None = None) -> str:
    loanwords = _loanwords(locale)
    return " ".join(loanwords.get(word, word) for word in _clean(text))


def find_phrase(text: str, phrases: Iterable[str], locale: Locale | None = None) -> str | None:
    phrases = list(phrases)
    for each in dict.fromkeys((None, locale)):
        spoken = normalise(text, each)
        for phrase in phrases:
            if (needle := normalise(phrase, each)) and re.search(rf"(?<!\S){re.escape(needle)}(?!\S)", spoken):
                return phrase
    return None
