import pytest

from scripts.pdf_layout_v3 import block_ranges, restore_paragraphs


def test_word_repairs_survive_without_the_added_paragraphs() -> None:
    raised = "Cashflow rose.\nRevenue was non\ufffeGAAP.\n\nOutlook"
    layout = "Cash flow rose.\n\nRevenue was non-\nGAAP.\n\nOutlook"
    assert restore_paragraphs(raised, layout) == (
        "Cash flow rose.\nRevenue was non-\nGAAP.\n\nOutlook"
    )


def test_unchanged_text_and_outer_whitespace_are_preserved() -> None:
    text = "\n\n $500 1 million \n\n(5)%\n"
    assert restore_paragraphs(text, text) == text


def test_small_paragraphs_join_up_to_the_limit() -> None:
    text = "aaaa\n\nbbbb\n\ncccc"
    assert [text[a:b] for a, b in block_ranges(text, 10)] == ["aaaa\n\nbbbb", "cccc"]
    assert block_ranges(text, 9) == [(0, 4), (6, 10), (12, 16)]


def test_long_text_prefers_a_sentence_end_and_keeps_every_character() -> None:
    text = "One two three.\nFour five six seven eight nine ten."
    blocks = [text[a:b] for a, b in block_ranges(text, 24)]
    assert blocks[0] == "One two three."
    assert all(0 < len(block) <= 24 for block in blocks)
    assert "".join("".join(blocks).split()) == "".join(text.split())


def test_unbroken_text_is_split_at_the_limit() -> None:
    assert block_ranges("x" * 25, 10) == [(0, 10), (10, 20), (20, 25)]


def test_empty_pages_and_invalid_limits() -> None:
    assert block_ranges(" \n\n ") == []
    with pytest.raises(ValueError, match="limit"):
        block_ranges("text", 1)


def test_three_thousand_character_split_has_no_intermediate_m1_cut() -> None:
    text = ("a " * 2900).rstrip()
    assert block_ranges(text) == [(0, 2999), (3000, 5799)]
    assert block_ranges(" \x00\n\n  a\x00b  ") == [(6, 9)]
    assert block_ranges("a" * 1800 + ".\u00a0\n" + "b " * 1400)[0] == (0, 1801)
