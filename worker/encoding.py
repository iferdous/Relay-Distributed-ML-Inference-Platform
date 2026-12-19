"""Bound sentiment inputs and build fixed-width WordPiece tensors."""

import json
from pathlib import Path

import numpy as np
from tokenizers import Tokenizer
from tokenizers.models import WordPiece
from tokenizers.normalizers import BertNormalizer
from tokenizers.pre_tokenizers import BertPreTokenizer
from tokenizers.processors import BertProcessing

MAX_BODY_BYTES = 16_384
MAX_TEXT_CHARACTERS = 4_096
MAX_BATCH_ITEMS = 32


class InvalidInput(ValueError):
    """An inference input violates the sentiment contract."""


def validate_text(text: object) -> None:
    if not isinstance(text, str) or not text.strip():
        raise InvalidInput("text must contain at least one non-whitespace character.")
    if len(text) > MAX_TEXT_CHARACTERS:
        raise InvalidInput(f"text exceeds {MAX_TEXT_CHARACTERS} characters.")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidInput("text must be valid UTF-8.") from None


class SentimentEncoder:
    def __init__(self, bundle: Path, runtime: dict):
        self.max_length = runtime["max_sequence_tokens"]
        if type(self.max_length) is not int or not 2 <= self.max_length <= 512:
            raise ValueError("Unsupported sequence length.")
        if not runtime["pad_to_max_length"] or runtime["truncation_side"] != "right":
            raise ValueError("The sentiment adapter requires fixed padding and right truncation.")
        tokenizer_config = json.loads((bundle / "tokenizer_config.json").read_text())
        if tokenizer_config.get("do_lower_case") is not True:
            raise ValueError("The pinned tokenizer must use lowercase WordPiece.")
        tokenizer = Tokenizer(WordPiece.from_file(str(bundle / "vocab.txt"), unk_token="[UNK]"))
        special_tokens = {token: tokenizer.token_to_id(token) for token in ("[UNK]", "[SEP]", "[CLS]", "[PAD]", "[MASK]")}
        if any(value is None for value in special_tokens.values()):
            raise ValueError("A required BERT token is missing from the vocabulary.")
        tokenizer.add_special_tokens(list(special_tokens))
        tokenizer.normalizer = BertNormalizer(lowercase=True)
        tokenizer.pre_tokenizer = BertPreTokenizer()
        tokenizer.post_processor = BertProcessing(
            ("[SEP]", special_tokens["[SEP]"]), ("[CLS]", special_tokens["[CLS]"])
        )
        tokenizer.enable_truncation(max_length=self.max_length, direction="right")
        tokenizer.enable_padding(length=self.max_length, pad_id=special_tokens["[PAD]"])
        self.tokenizer = tokenizer

    def encode(self, texts: list[str]) -> tuple[dict[str, np.ndarray], list[bool]]:
        if not 1 <= len(texts) <= MAX_BATCH_ITEMS:
            raise InvalidInput(f"A batch must contain 1 to {MAX_BATCH_ITEMS} items.")
        for text in texts:
            validate_text(text)
        encoded = self.tokenizer.encode_batch(texts)
        return {
            "input_ids": np.asarray([item.ids for item in encoded], dtype=np.int64),
            "attention_mask": np.asarray([item.attention_mask for item in encoded], dtype=np.int64),
        }, [bool(item.overflowing) for item in encoded]
