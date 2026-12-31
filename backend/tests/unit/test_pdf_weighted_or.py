"""Offline PostgreSQL statement and comparison checks without touching an archive."""

import json
from unittest.mock import patch

import pytest

from scripts import pdf_weighted_or as pg
from scripts.compare_pdf_chunking import candidates, compare
from scripts.pdf_comparison_corpus import Question
from tests.unit.test_compare_pdf_chunking import question, report


def test_production_sql_and_search_fallbacks() -> None:
    q = question("500 MW")
    explicit = Question(
        "1A02", q.case.model_copy(update={"question": "revenue OR capacity"}), q.aliases
    )
    lexemes = [["compani", "energi"], ["revenu", "capac"], [], list(map(str, range(17)))]
    with patch.object(pg, "_execute", return_value="\n".join(map(json.dumps, lexemes)).encode()):
        statements, fallback = pg.prepare([q, explicit, q, q])
    assert fallback == ["1A02", "1A01", "1A01"]
    assert "scoped_lexeme_frequencies" in statements[0]
    assert "array_to_tsvector" in statements[0]
    # Words of the added context count half and never change how rare a word is.
    assert statements[0].count("chunks.context_vector @@") == 2
    assert statements[0].count(".context_0 THEN 0.5 *") == 1
    assert "FILTER (WHERE scoped_lexeme_matches.context" not in statements[0]
    assert all("websearch_to_tsquery" in sql and "ts_rank_cd" in sql for sql in statements[1:])
    assert all("LIMIT 10" in sql and "chunks.id ASC" in sql for sql in statements)
    assert "revenue OR capacity" not in statements[1]


def test_both_arms_scored_against_same_questions_and_bm25() -> None:
    with patch.object(
        pg, "_execute", side_effect=[b'["capac"]', b"[0,[1],2.2]", b"[0,[1],1.2]"]
    ) as execute:
        result = compare([report()], [question("500 MW")], weighted_or=True)
    stats = result["postgresql"]
    assert isinstance(stats, dict)
    assert stats["weighted_questions"] == 1 and not stats["websearch_fallback"]
    assert stats["lost_at_10"] == ["1A01.1"]
    assert stats["preview_vs_bm25"]["lost_at_10"] == ["1A01.1"]
    assert stats["baseline_vs_bm25"]["lost_at_10"] == []
    for call in execute.call_args_list[1:]:
        sql = call.args[0]
        assert "CREATE TEMP TABLE chunks" in sql and "pg_temp.chunks" in sql
        assert "500 MW" not in sql and sql.endswith("ROLLBACK;\n")
        assert "to_tsvector('english'" in sql


@pytest.mark.parametrize("reply", [b"", b"[1,[0],1]", b"[0,[0,0],1]", b"[0,[3],1]", b"[0,[-1],1]"])
def test_missing_or_invalid_ranks_fail_closed(reply: bytes) -> None:
    with patch.object(pg, "_execute", return_value=reply), pytest.raises(ValueError):
        pg.rankings(list(candidates(report(), False)), ["SELECT 1"])
