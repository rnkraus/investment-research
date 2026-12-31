"""Offline cost preview with the indexing service's real batching and rounding rules."""

from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from investment_research.api.dependencies import get_container, get_workspace_context
from investment_research.main import create_app
from investment_research.modules.operations.application import (
    ProviderBudgetPolicy,
    ProviderCostPolicy,
)
from investment_research.modules.operations.domain import ProviderUsage
from investment_research.modules.processing.application import (
    PDF_SEARCH_CONTEXT_PROFILE,
    ProcessingRunUnavailableError,
)
from investment_research.modules.processing.pdf_preview import (
    ConfirmPdfUpgrade,
    PdfLayoutPreview,
    estimate_pdf_layout,
    estimate_reread,
)
from investment_research.modules.search.contracts import M1_EMBEDDING_BATCH_LIMIT
from investment_research.modules.search.indexing import (
    document_embedding_batches,
    embedding_input_bytes,
)
from investment_research.settings import ApiSettings
from tests.unit.test_chunk_layout import item
from tests.unit.test_processing_routes import make_context


def quote(texts: list[str], *, separate: bool = False) -> PdfLayoutPreview:
    return estimate_pdf_layout(
        tuple(item(i, i + 1 if separate else 1, text).block for i, text in enumerate(texts)),
        document_type="earnings_brief",
        remaining_micro_usd=0,
        cost_policy=ProviderCostPolicy(20_000, 0),
    )


def test_quote_bills_utf8_including_separators_and_keeps_source_pages() -> None:
    result = quote(["€", "📈"])
    assert (result.current_chunks, result.projected_chunks, result.embedding_bytes) == (2, 1, 8)
    assert quote(["€", "📈"], separate=True).projected_chunks == 2
    assert result.preview_cost_micro_usd == result.remaining_micro_usd == 0
    assert "📈" not in result.model_dump_json()
    assert result.single_pass_micro_usd == 1 and result.with_retries_micro_usd == 2


def test_quote_rounds_up_per_batch_and_respects_both_limits() -> None:
    result = quote(["x"] * 17, separate=True)
    assert result.batches == 2 and result.single_pass_micro_usd == 2
    result = quote(["x" * 4000] * 8 + ["x"])
    assert result.batches == 2 and result.single_pass_micro_usd == 641
    with pytest.raises(ValueError):
        quote([])


def test_quote_for_reading_again_covers_more_text_than_is_stored() -> None:
    version, run = uuid4(), uuid4()
    result = estimate_reread(
        version=version,
        active_run=run,
        profile=PDF_SEARCH_CONTEXT_PROFILE,
        stored_bytes=100_000,
        current_chunks=40,
        remaining_micro_usd=9_999,
        cost_policy=ProviderCostPolicy(20_000, 0),
    )
    assert (result.document_version_id, result.active_run_id) == (version, run)
    assert result.action == "reread" and result.projected_chunks is None
    assert result.embedding_bytes == 126_000 and result.batches == 4 + 3
    assert result.single_pass_micro_usd == 2_520 + 7
    assert result.with_retries_micro_usd == 2 * result.single_pass_micro_usd
    assert not result.can_submit
    # The confirmation must be able to name the complete target.
    ConfirmPdfUpgrade(
        request_id=uuid4(),
        expected_run=run,
        preview_config=result.preview_config,
        embedding_config_version=result.embedding_config_version,
        with_retries_micro_usd=result.with_retries_micro_usd,
        confirmed=True,
    )
    for part in ("parser_version", "parser_config_version", "chunking_config_version"):
        assert getattr(PDF_SEARCH_CONTEXT_PROFILE, part) in result.preview_config


@pytest.mark.parametrize("size", [51, 60, 250, 3_000])
def test_quote_for_reading_again_covers_every_pass_within_its_limits(size: int) -> None:
    prices = ProviderCostPolicy(20_000, 0)
    result = estimate_reread(
        version=uuid4(),
        active_run=uuid4(),
        profile=PDF_SEARCH_CONTEXT_PROFILE,
        stored_bytes=100_000,
        current_chunks=40,
        remaining_micro_usd=9_999,
        cost_policy=prices,
    )
    # Short chunks reach the limit of requests first, long ones the limit of bytes.
    count = min(result.batches * M1_EMBEDDING_BATCH_LIMIT, result.embedding_bytes // size)
    chunks = [item(i, i + 1, "x" * size).block for i in range(count)]
    batches = document_embedding_batches(chunks)
    paid = sum(
        prices.cost_for(ProviderUsage(input_units=embedding_input_bytes(batch), output_units=0))
        for batch in batches
    )

    assert len(batches) <= result.batches
    assert paid <= result.single_pass_micro_usd


def test_quote_route_is_free_scoped_and_bound_to_the_active_run() -> None:
    app = create_app(ApiSettings(environment="test"))
    container = Mock()
    service = container.processing_recovery
    app.dependency_overrides[get_container] = lambda: container
    app.dependency_overrides[get_workspace_context] = make_context
    result = quote(["Private synthetic body"])
    container.settings.provider_monthly_budget_micro_usd = 5000
    service.preview_pdf.return_value = result
    path = f"/api/v1/processing-runs/by-version/{result.document_version_id}/pdf-layout-preview"
    url = f"{path}?expected_run={result.active_run_id}"
    client = TestClient(app)
    try:
        assert client.get(path).status_code == 422
        assert client.post(url).status_code == 405
        response = client.get(url)
        assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
        assert response.json() == result.model_dump(mode="json")
        service.preview_pdf.assert_called_once_with(
            make_context(),
            result.document_version_id,
            result.active_run_id,
            ProviderBudgetPolicy(5000),
        )
        service.preview_pdf.side_effect = ProcessingRunUnavailableError
        assert client.get(f"{path}?expected_run={uuid4()}").status_code == 404
        service.preview_pdf.side_effect = SQLAlchemyError("Private synthetic body")
        failure = client.get(url)
        assert failure.status_code == 500 and "Private synthetic body" not in failure.text
        container.settings.provider_monthly_budget_micro_usd = None
        assert client.get(url).status_code == 404
        assert service.preview_pdf.call_count == 3
    finally:
        client.close()


def test_confirm_pdf_requires_explicit_consent_and_a_bound_quote() -> None:
    from investment_research.modules.processing.application import ProcessingRunConflictError

    app = create_app(ApiSettings(environment="test"))
    container = Mock()
    container.settings.provider_monthly_budget_micro_usd = 5000
    queue = container.processing_recovery.queue_pdf
    app.dependency_overrides[get_container] = lambda: container
    app.dependency_overrides[get_workspace_context] = make_context
    version, request_id, run = uuid4(), uuid4(), uuid4()
    path = f"/api/v1/processing-runs/by-version/{version}/pdf-layout-upgrade"
    payload = dict(
        request_id=str(request_id),
        expected_run=str(uuid4()),
        confirmed=True,
        preview_config="report",
        embedding_config_version="embedding-v1",
        with_retries_micro_usd=35,
    )
    queue.return_value = run
    client = TestClient(app)
    try:
        for change in (
            {"confirmed": False},
            {"confirmed": 1},
            {"with_retries_micro_usd": -1},
            {"workspace_id": str(uuid4())},
        ):
            assert client.post(path, json={**payload, **change}).status_code == 422
        queue.assert_not_called()
        response = client.post(path, json=payload)
        assert response.status_code == 202 and "no-store" in response.headers["cache-control"]
        assert response.json() == dict(
            request_id=str(request_id), processing_run_id=str(run), document_version_id=str(version)
        )
        assert queue.call_args.args[:3] == (make_context(), version, ProviderBudgetPolicy(5000))
        assert queue.call_args.args[3].model_dump(mode="json") == payload
        for error, status in (
            (ProcessingRunConflictError, 409),
            (ProcessingRunUnavailableError, 404),
            (SQLAlchemyError, 500),
        ):
            queue.side_effect = error
            assert client.post(path, json=payload).status_code == status
    finally:
        client.close()


def test_pdf_batch_requires_distinct_targets_explicit_consent_and_scoped_progress() -> None:
    from investment_research.modules.processing.application import ProcessingRunConflictError
    from investment_research.modules.processing.domain import ProcessingState
    from investment_research.modules.processing.pdf_batch import (
        PdfBatchResult,
        PdfBatchResultItem,
        summarize_batch,
    )

    app = create_app(ApiSettings(environment="test"))
    container = Mock()
    container.settings.provider_monthly_budget_micro_usd = 5000
    service = container.processing_recovery
    app.dependency_overrides[get_container] = lambda: container
    app.dependency_overrides[get_workspace_context] = make_context
    path = "/api/v1/processing-runs/pdf-batches"
    item_quote = quote(["Synthetic"]).model_copy(
        update={"remaining_micro_usd": 5000, "can_submit": True}
    )
    preview = summarize_batch((item_quote,))
    service.preview_pdf_batch.return_value = preview
    target = dict(
        document_version_id=str(item_quote.document_version_id),
        expected_run=str(item_quote.active_run_id),
    )
    result = PdfBatchResult(
        request_id=uuid4(),
        items=(
            PdfBatchResultItem(
                document_version_id=item_quote.document_version_id,
                processing_run_id=uuid4(),
                state=ProcessingState.CAPTURED,
            ),
        ),
    )
    service.queue_pdf_batch.return_value = service.pdf_batch_status.return_value = result
    payload = dict(
        items=[target],
        request_id=str(result.request_id),
        quote_digest=preview.quote_digest,
        with_retries_micro_usd=preview.with_retries_micro_usd,
        confirmed=True,
    )
    client = TestClient(app)
    try:
        oversized = [
            dict(document_version_id=str(uuid4()), expected_run=str(uuid4())) for _ in range(21)
        ]
        for items in ([], [target, target], oversized):
            assert client.post(path + "/preview", json={"items": items}).status_code == 422
        service.preview_pdf_batch.assert_not_called()
        response = client.post(path + "/preview", json={"items": [target]})
        assert response.json() == preview.model_dump(mode="json")
        assert "no-store" in response.headers["cache-control"]
        for change in (
            {"confirmed": False},
            {"confirmed": 1},
            {"with_retries_micro_usd": 0},
            {"quote_digest": "invalid"},
            {"workspace_id": str(uuid4())},
        ):
            assert client.post(path, json={**payload, **change}).status_code == 422
        service.queue_pdf_batch.assert_not_called()
        response = client.post(path, json=payload)
        assert response.status_code == 202 and "no-store" in response.headers["cache-control"]
        assert response.json() == result.model_dump(mode="json")
        assert service.queue_pdf_batch.call_args.args[1].model_dump(mode="json") == payload
        status_url = f"{path}/{result.request_id}"
        status = client.get(status_url)
        assert status.json() == response.json() and "no-store" in status.headers["cache-control"]
        service.pdf_batch_status.assert_called_once_with(make_context(), result.request_id)
        service.pdf_batch_status.side_effect = ProcessingRunUnavailableError
        assert client.get(status_url).status_code == 404
        service.queue_pdf_batch.side_effect = ProcessingRunConflictError
        assert client.post(path, json=payload).status_code == 409
    finally:
        client.close()
