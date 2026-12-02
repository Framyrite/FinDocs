"""Split TXT content into overlapping token-based character ranges."""

from typing import NamedTuple

from tokenizers import Tokenizer

from .errors import EmptyDocumentError, TokenizerContractError

CHUNK_SIZE = 350
CHUNK_OVERLAP = 50
CHUNK_STEP = CHUNK_SIZE - CHUNK_OVERLAP


class TokenWindow(NamedTuple):
    """Original-text coordinates and the number of tokens in the window."""

    start_char: int
    end_char: int
    token_count: int


def split_into_chunk_ranges(
    text: str,
    tokenizer: Tokenizer,
) -> list[tuple[int, int]]:
    """Return character ranges for overlapping token windows."""
    return [
        (window.start_char, window.end_char) for window in split_into_token_windows(text, tokenizer)
    ]


def split_into_token_windows(text: str, tokenizer: Tokenizer) -> list[TokenWindow]:
    """Return character ranges and token counts from a single encoding."""
    if not text.strip():
        raise EmptyDocumentError("TXT-файл пуст или содержит только пробельные символы.")

    tokenizer.no_truncation()
    tokenizer.no_padding()

    encoding = tokenizer.encode(
        text,
        add_special_tokens=False,
    )

    offsets: list[tuple[int, int]] = []

    for start, end in encoding.offsets:
        # Empty token offsets are ignored by the contract.
        if start == end:
            continue

        if not 0 <= start < end <= len(text):
            raise TokenizerContractError("Токенизатор вернул недопустимые координаты.")

        if offsets:
            previous_start, previous_end = offsets[-1]

            if start < previous_end and not (start == previous_start and end > previous_end):
                raise TokenizerContractError("Токенизатор нарушил порядок координат.")

        offsets.append((start, end))

    if not offsets:
        raise TokenizerContractError("Токенизатор не вернул токены с допустимыми координатами.")

    token_count = len(offsets)

    windows: list[TokenWindow] = []

    for token_start in range(0, token_count, CHUNK_STEP):
        token_end = min(
            token_start + CHUNK_SIZE,
            token_count,
        )

        start_char = 0 if token_start == 0 else offsets[token_start][0]

        end_char = len(text) if token_end == token_count else offsets[token_end - 1][1]

        windows.append(TokenWindow(start_char, end_char, token_end - token_start))

        if token_end == token_count:
            break

    return windows
