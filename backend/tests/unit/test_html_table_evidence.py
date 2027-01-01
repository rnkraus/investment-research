"""One SEC table from the parser to the answer model and the evidence check, without a provider."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from openai import OpenAI
from pydantic import ValidationError
from sqlalchemy.orm import Session

import investment_research.infrastructure.evidence.openai as support
import investment_research.infrastructure.generation.openai_citable_units as adapter
from investment_research.infrastructure.evidence.sec_tables import load_html_table, table_entries
from investment_research.infrastructure.parsing.sec_html import extract_html
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    BoundCandidate,
    BoundMember,
    ContextualStatementSupportInput,
    TableCellContext,
)
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.domain import StructureBlock, StructureBlockType
from investment_research.modules.processing.html_periods import HTML_CONTEXT_VERSION
from investment_research.modules.processing.html_tables import HtmlTable
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import (
    build_citable_unit_catalog,
    resolve_citable_unit_ids,
)
from investment_research.modules.research.contracts import CanonicalCandidateSource, ResearchModel
from tests.unit.test_statement_support_context import (
    make_document_source_and_reference,
    prepare_document,
)

CONTEXT = WorkspaceContext(user_id=UUID(int=1), workspace_id=UUID(int=2))
VERSION_ID, RUN_ID = UUID(int=6), UUID(int=5)
MARKUP = """
<p>Cedar Systems</p><p>Reconciliation of GAAP to non-GAAP results</p><p>(In millions)</p>
<table>
<tr><td></td><td colspan="2">Three Months Ended</td><td colspan="2">Nine Months Ended</td></tr>
<tr><td></td><td colspan="2">Sep 26, 2026</td><td colspan="2">Sep 26, 2026</td></tr>
<tr><td>Non-GAAP operating income</td><td>$</td><td>120</td><td>$</td><td>300</td></tr>
<tr><td>Unclear row</td><td>7</td><td>8</td><td>9</td><td>10</td></tr>
</table>
"""


def publish(markup: str = MARKUP) -> tuple[list[StructureBlock], list[dict[str, object]]]:
    """Store the parser output as the publication does."""

    blocks: list[StructureBlock] = []
    manifest: list[dict[str, object]] = []
    for data in extract_html(markup.encode()).blocks:
        block = StructureBlock(
            id=UUID(int=100 + data.ordinal),
            workspace_id=CONTEXT.workspace_id,
            processing_run_id=RUN_ID,
            document_version_id=VERSION_ID,
            source_locator_kind=SourceLocatorKind.HTML_BLOCK,
            page_number=None,
            block_type=StructureBlockType(data.kind),
            ordinal=data.ordinal,
            text=data.text,
            start_character=data.start_character,
            end_character=data.end_character,
            created_at=datetime(2027, 1, 1, tzinfo=UTC),
        )
        blocks.append(block)
        manifest.append(
            {
                "id": str(block.id),
                "ordinal": block.ordinal,
                "digest": sha256(data.text.encode()).hexdigest(),
                "cell": list(data.cell) if data.cell else None,
                "continues_paragraph": False,
                **({"grid": list(data.grid)} if data.grid else {}),
            }
        )
    return blocks, manifest


def load(blocks: list[StructureBlock], entries: list[dict[str, object]]) -> HtmlTable:
    db = cast(Session, SimpleNamespace(scalars=lambda _: blocks))
    return load_html_table(db, CONTEXT.workspace_id, VERSION_ID, RUN_ID, entries)


def make_binding() -> BoundCandidate:
    blocks, manifest = publish()
    entries = table_entries(manifest, blocks[-1].ordinal)
    assert entries is not None and len(entries) == len(blocks)
    cells = [
        block for block, entry in zip(blocks, manifest, strict=True) if entry["cell"] is not None
    ]
    members, start = [], 0
    for ordinal, block in enumerate(cells):
        members.append(BoundMember(ordinal, start, block))
        start += len(block.text) + 1
    source = CanonicalCandidateSource(
        retrieval_candidate_id=UUID(int=7),
        chunk_id=UUID(int=8),
        document_id=UUID(int=9),
        document_version_id=VERSION_ID,
        structure_block_id=cells[0].id,
        source_locator_kind=SourceLocatorKind.HTML_BLOCK,
        page_number=None,
        text="\t".join(block.text for block in cells),
    )
    return BoundCandidate(source, tuple(members), table=load(blocks, entries))


def make_generation_input(*, labels: bool = True) -> CitableAnswerGenerationInput:
    binding = make_binding()
    catalog = build_citable_unit_catalog(
        context=CONTEXT,
        research_request_id=UUID(int=3),
        sources=(
            CitableUnitSource(
                source=binding.source,
                block=binding.members[0].block,
                html_tail=tuple(member.block for member in binding.members[1:]),
                html_table=binding.table if labels else None,
            ),
        ),
    )
    return CitableAnswerGenerationInput.from_catalog(
        context=CONTEXT, question="What was operating income?", catalog=catalog
    )


def make_generator() -> adapter.OpenAICitableUnitAnswerGenerator:
    return adapter.OpenAICitableUnitAnswerGenerator(client=cast(OpenAI, SimpleNamespace()))


def test_answer_model_receives_values_with_labels_and_no_uncertain_number() -> None:
    data = make_generation_input()
    serialized = make_generator()._serialize_input(data)
    (source,) = json.loads(serialized)["sources"]
    table = source["table"]
    (line,) = table["rows"]
    assert line["row"] == "Non-GAAP operating income"
    values = {shown: table["columns"][key] for _, key, shown in line["values"]}
    assert values == {
        "$120": ["Three Months Ended", "Sep 26, 2026"],
        "$300": ["Nine Months Ended", "Sep 26, 2026"],
    }
    assert table["unit"] == "(In millions)"
    assert "non-GAAP" in table["title"]
    assert table["unclear_values"] is True
    plain = [unit["text"] for unit in source["units"]]
    assert "Unclear row" in plain
    assert not {"7", "8", "9", "10", "$"} & set(plain)


def test_uncertain_numbers_have_no_handle_that_a_statement_could_cite() -> None:
    data = make_generation_input()
    schema = adapter.citable_answer_schema(data.catalog).model_json_schema()
    allowed = set(schema["$defs"]["SourceUnitId"]["enum"])
    texts = {
        unit.text for ordinal, unit in enumerate(data.catalog.units, 1) if f"u{ordinal}" in allowed
    }
    assert {"120", "300"} <= texts
    assert not {"7", "8", "9", "10", "$", "Non-GAAP operating income"} & texts


def test_a_document_without_column_spans_keeps_its_recorded_input() -> None:
    generator, data = make_generator(), make_generation_input(labels=False)
    (source,) = json.loads(generator._serialize_input(data))["sources"]
    assert source.keys() == {"units", "after"}
    assert [unit["text"] for unit in source["units"]].count("$") == 2
    instructions = generator._request_instructions(data)
    assert adapter._HTML_TABLE_INSTRUCTIONS not in instructions
    marked = generator._request_instructions(make_generation_input())
    assert marked == instructions + adapter._HTML_TABLE_INSTRUCTIONS


def test_changed_cell_text_blocks_the_reading() -> None:
    blocks, manifest = publish()
    blocks[-1] = blocks[-1].model_copy(update={"text": "5"})
    with pytest.raises(ValueError):
        load(blocks, manifest)


def test_reading_of_one_table_survives_input_revalidation() -> None:
    data = make_generation_input()
    assert data.revalidated() == data


def support_request(text: str) -> ContextualStatementSupportInput:
    """Cite one cell of the table through the canonical source contracts."""

    binding = make_binding()
    place = next(m.start for m in binding.members if m.block.text == text)
    source, _ = make_document_source_and_reference(kind=SourceLocatorKind.HTML_BLOCK)
    first = binding.members[0].block
    attribution = source.document_attribution_context
    assert attribution is not None
    source = source.model_copy(
        update={
            "html_binding": binding,
            "retrieval_candidate_id": binding.source.retrieval_candidate_id,
            "chunk_text": binding.source.text,
            "document_id": binding.source.document_id,
            "document_version_id": VERSION_ID,
            "document_current_version_id": VERSION_ID,
            "processing_run_id": RUN_ID,
            "structure_block_id": first.id,
            "structure_block_text": first.text,
            "document_attribution_context": attribution.model_copy(
                update={
                    "processing_run_id": RUN_ID,
                    "document_id": binding.source.document_id,
                    "document_version_id": VERSION_ID,
                }
            ),
        }
    )
    unit = next(u for u in make_generation_input().catalog.units if u.chunk_start == place)
    reference = binding.replay(
        resolve_citable_unit_ids(
            context=CONTEXT,
            research_request_id=UUID(int=3),
            catalog=make_generation_input().catalog,
            source_unit_ids=(unit.source_unit_id,),
        )[0]
    )
    request = prepare_document(source, reference)
    assert request is not None
    return request


def test_evidence_check_receives_the_labels_of_the_cited_cell() -> None:
    request = support_request("300")
    fields = support.OpenAIStatementSupportEvaluator._input_fields(request)
    (item,) = cast(list[dict[str, object]], fields["evidence"])
    assert item["exact_text"] == "300"
    cell = cast(dict[str, object], item["table_cell"])
    assert cell["columns"] == ["Nine Months Ended", "Sep 26, 2026"]
    assert (cell["row"], cell["value"]) == ("Non-GAAP operating income", "$300")
    assert cell["unit"] == "(In millions)"
    rules = support._TABLE_CELL_SUPPORT_CRITERIA
    instructions = support._document_attribution_instructions
    assert instructions(True, (request,)).replace("\n" + rules, "") == instructions(True)


def test_a_cited_label_gets_no_labels_of_its_own() -> None:
    (item,) = support_request("Unclear row").evidence
    assert item.table_cell is None


def test_only_a_cell_of_an_sec_table_can_carry_table_labels() -> None:
    request = prepare_document(*make_document_source_and_reference())
    assert request is not None
    (item,) = request.evidence
    changed = item.model_copy(update={"table_cell": TableCellContext(row="Revenue", value="$1")})
    with pytest.raises(ValidationError, match="SEC table cell"):
        ContextualStatementSupportInput.model_validate(
            request.model_copy(update={"evidence": (changed,)}).model_dump()
        )


@pytest.mark.parametrize("model", list(ResearchModel))
def test_sec_tables_have_their_own_profile_versions(model: ResearchModel) -> None:
    plain = adapter.citable_answer_profile(model, table_pairs=True, image_evidence=True)
    tables = adapter.citable_answer_profile(
        model, table_pairs=True, image_evidence=True, html_tables=True
    )
    rules = f"-{HTML_CONTEXT_VERSION}"
    assert tables.prompt_version == plain.prompt_version + rules
    assert tables.generation_config_version == plain.generation_config_version + rules
