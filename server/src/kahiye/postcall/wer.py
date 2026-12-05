import string

STRIP = str.maketrans({char: " " for char in string.punctuation + "\u0964\u0965"})


def normalise(text: str) -> list[str]:
    return text.casefold().translate(STRIP).split()


def wer(ref: str, hyp: str) -> float:
    words, said = normalise(ref), normalise(hyp)
    if not words:
        raise ValueError("empty reference")
    row = list(range(len(said) + 1))
    for i, word in enumerate(words, 1):
        prev, row[0] = row[0], i
        for j, heard in enumerate(said, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (word != heard))
    return row[-1] / len(words)
