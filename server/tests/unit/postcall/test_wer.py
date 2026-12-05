import pytest

from kahiye.postcall.wer import normalise, wer


def test_wer_identical_is_zero():
    assert wer("haan ji theek hai", "haan ji theek hai") == 0.0


@pytest.mark.parametrize(
    ("hyp", "expected"),
    [
        ("haan ji theek nahi", 0.25),
        ("haan ji theek hai na", 0.25),
        ("haan theek hai", 0.25),
        ("ji haan", 0.75),
        ("", 1.0),
    ],
)
def test_wer_counts_substitutions_insertions_deletions(hyp, expected):
    assert wer("haan ji theek hai", hyp) == expected


def test_wer_ignores_danda_and_case():
    assert normalise("  हाँ जी।  Theek   hai, OK?॥") == ["हाँ", "जी", "theek", "hai", "ok"]
    assert wer("हाँ जी। ठीक है॥", "हाँ जी ठीक है") == 0.0
    assert wer("Haan, JI!", "haan ji") == 0.0


def test_wer_of_an_empty_reference_is_refused():
    with pytest.raises(ValueError, match="empty reference"):
        wer("।", "haan")
