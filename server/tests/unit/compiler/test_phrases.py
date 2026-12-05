import re

import pytest

from kahiye.compiler import find_phrase, load_platform_texts, normalise

EVERY_PHRASE = [
    phrase
    for texts in load_platform_texts().locales.values()
    for phrases in (texts.phrases.opt_out, texts.phrases.escalation, texts.phrases.decline_recording)
    for phrase in phrases
]


@pytest.mark.parametrize(
    "text, phrase, found",
    [
        ("मुझे दोबारा कॉल मत करना", "दोबारा कॉल मत", True),
        ("bhai dobara call mat karna", "dobara call mat", True),
        ("please कॉल मत करना ji", "कॉल मत करना", True),
        ("Don't call me again.", "don't call me", True),
        ("Don’t call me again.", "don't call me", True),
        ("रिकॉर्डमत", "रिकॉर्ड मत", False),
        ("दोबारा कॉल मतलब क्या", "दोबारा कॉल मत", False),
        ("रिकॉर्डिंग बंदी", "रिकॉर्डिंग बंद", False),
    ],
)
def test_phrase_matching_is_devanagari_aware(text, phrase, found):
    assert find_phrase(text, [phrase]) == (phrase if found else None)


def test_ascii_word_boundaries_would_split_on_a_matra():
    assert re.search(r"\bरिकॉर्डिंग बंद\b", "रिकॉर्डिंग बंदी")
    assert find_phrase("रिकॉर्डिंग बंदी", ["रिकॉर्डिंग बंद"]) is None


@pytest.mark.parametrize(
    "text", ["फोन मत करना", "\u095e\u094b\u0928 \u092e\u0924 \u0915\u0930\u0928\u093e", "फ़ोन मत करना"]
)
def test_nuqta_variants_match(text):
    assert find_phrase(text, ["फ़ोन मत करना"]) == "फ़ोन मत करना"
    assert normalise(text) == "फोन मत करना"


@pytest.mark.parametrize("greeting", ["नमस्ते", "नमस्ते जी, कैसे हैं?", "namaste", "Hello?", "hello hello"])
def test_greetings_never_match(greeting):
    assert find_phrase(greeting, EVERY_PHRASE) is None


def test_ascii_word_boundaries_are_not_used():
    assert find_phrase("I unsubscribed last week", ["unsubscribe"]) is None
    assert find_phrase("please unsubscribe.", ["unsubscribe"]) == "unsubscribe"
    assert find_phrase("नहीं, ठीक है", ["नहीं"]) == "नहीं"
    assert normalise("नहीं, ठीक है।") == "नहीं ठीक है"


def test_normalise_collapses_case_punctuation_and_quotes():
    assert normalise("  STOP   calling!! ") == "stop calling"
    assert normalise("'stop calling'") == "stop calling"
    assert normalise("don't") == "don't"
    assert normalise("कॉल मत करो॥") == "कॉल मत करो"


@pytest.mark.parametrize(
    "text, phrase",
    [
        ("मुझे call मत करो।", "कॉल मत करो"),
        ("मुझे CALL मत करो", "कॉल मत करो"),
        ("मुझे कॉल मत करो", "कॉल मत करो"),
        ("Phone मत करना", "फ़ोन मत करना"),
        ("recording मत करो", "रिकॉर्डिंग मत"),
        ("record मत कीजिए", "रिकॉर्ड मत"),
        ("ambulance बुलाओ", "एम्बुलेंस"),
        ("Emergency है", "इमरजेंसी"),
        ("मुझे call mat karo", "call mat karo"),
    ],
)
def test_hindi_code_mixed_loanwords_match(text, phrase):
    assert find_phrase(text, [phrase], "hi-IN") == phrase


def test_loanwords_map_whole_latin_tokens_only():
    assert normalise("मुझे Call मत करो।", "hi-IN") == "मुझे कॉल मत करो"
    assert normalise("doctor बुलाओ", "hi-IN") == normalise("डॉक्टर बुलाओ", "hi-IN")
    assert find_phrase("calling मत करो", ["कॉल मत करो"], "hi-IN") is None
    assert find_phrase("मुझे call मत करो", ["कॉल मत करो"], "en-IN") is None
    assert normalise("मुझे call मत करो") == "मुझे call मत करो"


def test_every_hindi_phrase_loanword_has_a_latin_spelling():
    texts = load_platform_texts().locales["hi-IN"]
    spellings = {normalise(word) for word in texts.loanwords.values()}
    required = {"call", "phone", "recording", "record", "ambulance", "doctor", "hospital", "police", "emergency"}
    assert required | {"number", "message"} <= set(texts.loanwords)
    assert {"कॉल", "फोन", "रिकॉर्ड", "रिकॉर्डिंग", "एम्बुलेंस", "इमरजेंसी"} <= spellings
