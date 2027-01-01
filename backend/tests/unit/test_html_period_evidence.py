"""The period line of an SEC paragraph from the parser to both models, without a provider."""

import json
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

import investment_research.infrastructure.evidence.openai as support
import investment_research.infrastructure.generation.openai_citable_units as adapter
from investment_research.answer_composition import _validation_profile
from investment_research.infrastructure.evidence.sec_periods import (
    load_period_lines,
    period_entries,
)
from investment_research.infrastructure.openai_models import support_config_version
from investment_research.modules.documents.domain import SourceLocatorKind
from investment_research.modules.evidence.contracts import (
    BoundCandidate,
    BoundMember,
    ContextualStatementSupportInput,
)
from investment_research.modules.processing.domain import StructureBlock
from investment_research.modules.processing.html_periods import (
    HTML_CONTEXT_VERSION,
    HTML_PERIOD_VERSION,
)
from investment_research.modules.processing.html_tables import HTML_TABLE_VERSION
from investment_research.modules.processing.image_evidence import IMAGE_EVIDENCE_PROMPT_VERSION
from investment_research.modules.processing.pdf_table_pairs import TABLE_PAIR_VERSION
from investment_research.modules.research.citable_unit_contracts import (
    CitableAnswerGenerationInput,
    CitableUnitSource,
)
from investment_research.modules.research.citable_units import build_citable_unit_catalog
from investment_research.modules.research.contracts import (
    CanonicalCandidateSource,
    ResearchModel,
    UnvalidatedEvidenceReference,
)
from investment_research.modules.sec.sources import SecSourceUnavailableError
from tests.unit.test_html_table_evidence import (
    CONTEXT,
    RUN_ID,
    VERSION_ID,
    make_generator,
    publish,
)
from tests.unit.test_statement_support_context import (
    make_document_source_and_reference,
    prepare_document,
)

LINE = "Third Quarter 2031 Highlights"
VALUE = "Free cash flow was $4.4 billion."
MARKUP = f"""
<p>Cedar Systems</p><p>{LINE}</p>
<table><tr><td>Revenue</td><td>120</td></tr></table>
<p>{VALUE}</p><p>In 2030 it was $3.9 billion.</p>
"""
Entries = list[dict[str, object]]


def load(blocks: list[StructureBlock], entries: Entries) -> dict[UUID, str]:
    """Answer the query as PostgreSQL does, with the text blocks only."""
    texts = {each["ordinal"] for each in entries if each["cell"] is None}
    rows = [block for block in blocks if block.ordinal in texts]
    db = cast(Session, SimpleNamespace(scalars=lambda _: rows))
    return load_period_lines(db, CONTEXT.workspace_id, VERSION_ID, RUN_ID, entries)


def make_binding(*, periods: bool = True) -> BoundCandidate:
    """Select the two paragraphs below the table as one passage."""
    blocks, manifest = publish(MARKUP)
    passage = blocks[-2:]
    entries = period_entries(manifest, passage)
    assert entries == manifest
    source = CanonicalCandidateSource(
        retrieval_candidate_id=UUID(int=7),
        chunk_id=UUID(int=8),
        document_id=UUID(int=9),
        document_version_id=VERSION_ID,
        structure_block_id=passage[0].id,
        source_locator_kind=SourceLocatorKind.HTML_BLOCK,
        page_number=None,
        text="\n".join(block.text for block in passage),
    )
    members = (
        BoundMember(0, 0, passage[0]),
        BoundMember(1, len(passage[0].text) + 1, passage[1]),
    )
    return BoundCandidate(source, members, periods=load(blocks, entries) if periods else {})


def make_generation_input(*, periods: bool = True) -> CitableAnswerGenerationInput:
    binding = make_binding(periods=periods)
    first, second = (member.block for member in binding.members)
    catalog = build_citable_unit_catalog(
        context=CONTEXT,
        research_request_id=UUID(int=3),
        sources=(
            CitableUnitSource(
                source=binding.source,
                block=first,
                html_tail=(second,),
                html_periods=binding.periods,
            ),
        ),
    )
    return CitableAnswerGenerationInput.from_catalog(
        context=CONTEXT, question="What was free cash flow?", catalog=catalog
    )


def test_only_the_paragraph_without_a_year_gets_the_line() -> None:
    binding = make_binding()
    assert binding.periods == {binding.members[0].block.id: LINE}


def test_the_answer_model_sees_the_line_but_cannot_cite_it() -> None:
    generator, data = make_generator(), make_generation_input()
    (source,) = json.loads(generator._serialize_input(data))["sources"]
    (unit,) = (each["id"] for each in source["units"] if each["text"] == VALUE)
    assert source["period_lines"] == [{"line": LINE, "units": [unit]}]
    assert LINE not in {each.text for each in data.catalog.units}
    plain = make_generation_input(periods=False)
    assert "period_lines" not in generator._serialize_input(plain)
    assert generator._request_instructions(data) == (
        generator._request_instructions(plain) + adapter._PERIOD_LINE_INSTRUCTIONS
    )
    assert data.revalidated() == data


def support_request(text: str) -> ContextualStatementSupportInput:
    """Cite one paragraph of the passage through the canonical source contracts."""
    binding = make_binding()
    first = binding.members[0].block
    source, _ = make_document_source_and_reference(kind=SourceLocatorKind.HTML_BLOCK)
    assert source.document_attribution_context is not None
    identity = {
        "processing_run_id": RUN_ID,
        "document_id": binding.source.document_id,
        "document_version_id": VERSION_ID,
    }
    source = source.model_copy(
        update={
            **identity,
            "html_binding": binding,
            "retrieval_candidate_id": binding.source.retrieval_candidate_id,
            "chunk_text": binding.source.text,
            "document_current_version_id": VERSION_ID,
            "structure_block_id": first.id,
            "structure_block_text": first.text,
            "document_attribution_context": source.document_attribution_context.model_copy(
                update=identity
            ),
        }
    )
    place = binding.source.text.index(text)
    reference = binding.replay(
        UnvalidatedEvidenceReference(
            retrieval_candidate_id=binding.source.retrieval_candidate_id,
            start_character=place,
            end_character=place + len(text),
            exact_text=text,
        )
    )
    request = prepare_document(source, reference)
    assert request is not None
    return request


def test_the_evidence_check_receives_the_line_with_its_rules() -> None:
    request = support_request(VALUE)
    fields = support.OpenAIStatementSupportEvaluator._input_fields(request)
    (item,) = cast(list[dict[str, object]], fields["evidence"])
    assert (item["exact_text"], item["period_line"]) == (VALUE, LINE)
    instructions = support._document_attribution_instructions
    rules = "\n" + support._PERIOD_LINE_SUPPORT_CRITERIA
    assert rules in instructions(True, (request,))
    assert instructions(True, (request,)).replace(rules, "") == instructions(True)


def test_a_paragraph_with_its_own_year_is_checked_as_before() -> None:
    request = support_request("In 2030 it was $3.9 billion.")
    (item,) = request.evidence
    assert item.period_line is None
    assert "period_line" not in request.model_dump()["evidence"][0]


def test_only_an_sec_paragraph_can_carry_a_period_line() -> None:
    request = prepare_document(*make_document_source_and_reference())
    assert request is not None
    changed = request.evidence[0].model_copy(update={"period_line": LINE})
    with pytest.raises(ValidationError, match="SEC paragraph"):
        ContextualStatementSupportInput.model_validate(
            request.model_copy(update={"evidence": (changed,)}).model_dump()
        )


def test_a_line_of_another_passage_is_rejected() -> None:
    binding = make_binding()
    with pytest.raises(ValidationError, match="canonical block"):
        CitableUnitSource(
            source=binding.source,
            block=binding.members[0].block,
            html_tail=(binding.members[1].block,),
            html_periods={UUID(int=999): LINE},
        )


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_damaged_text_above_blocks_the_reading(damage: str) -> None:
    blocks, manifest = publish(MARKUP)
    if damage == "changed":
        blocks[1] = blocks[1].model_copy(update={"text": "Third Quarter 2032 Highlights"})
        with pytest.raises(ValueError):
            load(blocks, manifest)
    else:
        with pytest.raises(SecSourceUnavailableError):
            load(blocks[:1] + blocks[2:], manifest)


def test_nothing_is_loaded_if_no_paragraph_needs_a_period() -> None:
    blocks, manifest = publish(MARKUP)
    assert period_entries(manifest, blocks[-1:]) is None
    assert period_entries(manifest, blocks[2:4]) is None  # The table.


def test_one_version_names_the_rules_for_tables_and_periods() -> None:
    # Raise the common version when one of the others changes, then update this line.
    assert (HTML_CONTEXT_VERSION, HTML_TABLE_VERSION, HTML_PERIOD_VERSION) == (
        "sec-html-context-v2",
        "sec-html-tables-v2",
        "sec-html-periods-v2",
    )


@pytest.mark.parametrize("model", list(ResearchModel))
def test_every_version_fits_its_column_with_all_options(model: ResearchModel) -> None:
    profile = adapter.citable_answer_profile(
        model,
        statement_evidence_limit=8,
        table_pairs=True,
        image_evidence=True,
        html_tables=True,
    )
    assert profile.prompt_version.endswith(HTML_CONTEXT_VERSION)
    suffix = f"-{TABLE_PAIR_VERSION}-{IMAGE_EVIDENCE_PROMPT_VERSION}-{HTML_CONTEXT_VERSION}"
    support_version = support_config_version(model)
    names = (
        profile.generation_config_version,
        _validation_profile(model, True, suffix).validation_config_version,
        f"{support_version}-{support.M1_5_DOCUMENT_ATTRIBUTION_BATCH_VERSION}{suffix}",
    )
    assert max(map(len, names)) <= 128
