"""Verify scoped company links and their interaction with permanent deletion."""

from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

import pytest
from sqlalchemy import Engine, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from investment_research.infrastructure.database.company_unit_of_work import (
    create_company_read_unit_of_work_factory,
    create_company_write_unit_of_work_factory,
)
from investment_research.infrastructure.database.document_deletion import (
    PostgresDocumentDeletionRepository,
)
from investment_research.infrastructure.database.unused_companies import PostgresUnusedCompanies
from investment_research.infrastructure.search.company_priority import PostgresCompanyPriorityReader
from investment_research.modules.companies.application import (
    CompanyService,
    CompanyUnavailableError,
)
from investment_research.modules.companies.contracts import (
    CompanyListQuery,
    CreateCompanyCommand,
    UpdateCompanyDetailsCommand,
)
from investment_research.modules.companies.persistence import (
    CompanyRow,
    SqlAlchemyCompanyRepository,
)
from investment_research.modules.companies.ports import CompanyInUseError, CompanyNameConflictError
from investment_research.modules.documents.deletion_contracts import DeleteDocumentsCommand
from investment_research.modules.documents.persistence import DocumentCompanyRow
from investment_research.modules.research.company_search import MAX_COMPANIES
from investment_research.modules.research.follow_up import KNOWN_COMPANY_LIMIT
from investment_research.modules.sec.persistence import SecCompanyGroupRow
from tests.integration.factories import ResearchSource
from tests.integration.test_company_postgresql import make_company
from tests.integration.test_document_deletion_postgresql import PURGE_TIME, persist_unclaimed_source
from tests.integration.test_document_listing_postgresql import add_document


def make_link(source: ResearchSource, company: CompanyRow) -> DocumentCompanyRow:
    return DocumentCompanyRow(
        workspace_id=source.context.workspace_id,
        document_id=source.document.id,
        company_id=company.id,
        reviewed_by=source.context.user_id,
        reviewed_at=PURGE_TIME,
    )


def test_document_company_foreign_key_and_duplicate_link(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    own_company = CompanyRow.from_domain(make_company(owner.context))
    foreign_company = CompanyRow.from_domain(make_company(foreign.context))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([own_company, foreign_company])
        session.flush()
        session.add(make_link(owner, own_company))

    for company, sqlstate in ((foreign_company, "23503"), (own_company, "23505")):
        with pytest.raises(IntegrityError) as caught, Session(engine) as session, session.begin():
            session.add(make_link(owner, company))
        assert getattr(caught.value.orig, "sqlstate", None) == sqlstate

    with Session(engine) as session:
        link = session.scalars(
            select(DocumentCompanyRow).where(
                DocumentCompanyRow.workspace_id == owner.context.workspace_id
            )
        ).one()
        assert (link.method, link.review_status, link.reviewed_by) == (
            "MANUAL",
            "REVIEWED",
            owner.context.user_id,
        )


def test_explicit_company_short_name_resolves_only_an_unambiguous_workspace_prefix(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    own_company = CompanyRow.from_domain(make_company(owner.context, "Alder Technologies"))
    foreign_company = CompanyRow.from_domain(make_company(foreign.context, "Alder Systems"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([own_company, foreign_company])
        session.flush()
        session.add_all([make_link(owner, own_company), make_link(foreign, foreign_company)])

    reader = PostgresCompanyPriorityReader(sessionmaker(engine))
    documents = {owner.document.id, foreign.document.id}
    match = reader.resolve(owner.context, "Alder", documents, explicit_mention=True)
    assert match.document_ids == {owner.document.id}
    assert (match.reason, match.matched_company_count) == ("preferred_documents_found", 1)
    unmatched = reader.resolve(owner.context, "Alder", documents)
    assert not unmatched.document_ids
    assert (unmatched.reason, unmatched.matched_company_count) == ("no_company_match", 0)

    with Session(engine) as session, session.begin():
        session.add(CompanyRow.from_domain(make_company(owner.context, "Alder Services")))
    ambiguous = reader.resolve(owner.context, "Alder", documents, explicit_mention=True)
    assert not ambiguous.document_ids
    assert (ambiguous.reason, ambiguous.matched_company_count) == ("ambiguous_company_mention", 2)


def test_follow_up_company_mentions_are_workspace_scoped_and_fail_closed(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    halden = CompanyRow.from_domain(make_company(owner.context, "Halden Freight"))
    corvane = CompanyRow.from_domain(
        make_company(owner.context, "Corvane").model_copy(update={"ticker": "CRVN"})
    )
    foreign_company = CompanyRow.from_domain(make_company(foreign.context, "Osric"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([halden, corvane, foreign_company])
    reader = PostgresCompanyPriorityReader(sessionmaker(engine))

    found = reader.mentioned_companies(
        owner.context, ["What about CRVN and Osric?", "What was Halden Freight\u2019s revenue?"]
    )

    assert {(company.company_id, company.name, company.ticker) for company in found} == {
        (halden.id, "Halden Freight", None),
        (corvane.id, "Corvane", "CRVN"),
    }
    assert reader.mentioned_companies(owner.context, ["What was revenue in 2026?"]) == ()
    assert reader.mentioned_companies(foreign.context, ["What about Corvane?"]) == ()

    names = [f"Issuer {index:02d}" for index in range(KNOWN_COMPANY_LIMIT + 1)]
    with Session(engine) as session, session.begin():
        session.add_all(CompanyRow.from_domain(make_company(owner.context, name)) for name in names)
    assert reader.mentioned_companies(owner.context, [" and ".join(names)]) == ()


def test_company_search_accepts_unambiguous_short_names(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    halden, corvane, tarn, tarn_other = (
        CompanyRow.from_domain(make_company(owner.context, name))
        for name in ("Halden Freight, Inc.", "Corvane.example", "Tarn Mining", "Tarn Foods")
    )
    corvane.ticker = "CRVN"
    hidden = CompanyRow.from_domain(make_company(foreign.context, "Osric Works"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([halden, corvane, tarn, tarn_other, hidden])
    reader = PostgresCompanyPriorityReader(sessionmaker(engine))

    def found(question: str) -> set[UUID]:
        return set(reader.companies_to_search(owner.context, question))

    assert found("Why did Halden\u2019s margin fall?") == {halden.id}
    assert found("Compare Halden Freight and CRVN.") == {halden.id, corvane.id}
    assert found("What does Corvane expect?") == {corvane.id}
    # Two companies share this word, but only one the full name.
    assert found("What does Tarn expect?") == set()
    assert found("What does Tarn Mining expect?") == {tarn.id}
    assert found("What did Osric say?") == set()
    assert found("what did halden say?") == set()

    names = [f"Issuer{index} Group" for index in range(MAX_COMPANIES + 1)]
    with Session(engine) as session, session.begin():
        session.add_all(CompanyRow.from_domain(make_company(owner.context, name)) for name in names)
    assert len(found(" and ".join(names[:-1]))) == MAX_COMPANIES
    assert found(" and ".join(names)) == set()


def test_further_names_find_the_company_and_belong_to_one_only(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    halden, corvane = (
        CompanyRow.from_domain(make_company(owner.context, name))
        for name in ("Halden Freight, Inc.", "Corvane")
    )
    corvane.ticker = "CRVN"
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([halden, corvane])
        session.flush()
        # Both companies are in use, so neither gives up a name.
        session.add_all([make_link(owner, halden), make_link(owner, corvane)])
    factory = sessionmaker(engine)
    service = CompanyService(
        write_unit_of_work_factory=create_company_write_unit_of_work_factory(factory),
        read_unit_of_work_factory=create_company_read_unit_of_work_factory(factory),
    )
    names = UpdateCompanyDetailsCommand(also_known_as=("HFRT", "Quillmap"))
    assert service.update_details(owner.context, halden.id, names).also_known_as == (
        "HFRT",
        "Quillmap",
    )
    # Changing another field keeps the names.
    renamed = UpdateCompanyDetailsCommand(name="Halden Freight Group")
    assert service.update_details(owner.context, halden.id, renamed).also_known_as == (
        "HFRT",
        "Quillmap",
    )
    listed = service.list_companies(owner.context, CompanyListQuery(q="quill"))
    assert [item.company_id for item in listed.items] == [halden.id]

    reader = PostgresCompanyPriorityReader(factory)

    def found(question: str) -> set[UUID]:
        return set(reader.companies_to_search(owner.context, question))

    assert found("How did HFRT and CRVN grow?") == {halden.id, corvane.id}
    assert found("What are Quillmap\u2019s sales?") == {halden.id}
    assert found("open the quillmap of hfrt") == set()
    assert reader.companies_to_search(foreign.context, "How did HFRT grow?") == ()
    documents = {owner.document.id}
    assert reader.resolve(owner.context, "Quillmap sales?", documents).document_ids == documents

    for company, command in (
        (corvane, {"also_known_as": ["hfrt"]}),
        (corvane, {"also_known_as": ["Halden Freight Group"]}),
        (corvane, {"name": "QUILLMAP"}),
        (corvane, {"ticker": "HFRT"}),
        (halden, {"also_known_as": ["Crvn"]}),
    ):
        with pytest.raises(CompanyNameConflictError):
            service.update_details(
                owner.context, company.id, UpdateCompanyDetailsCommand.model_validate(command)
            )
    with pytest.raises(CompanyNameConflictError):
        service.create(owner.context, CreateCompanyCommand(name="Quillmap"))
    with pytest.raises(CompanyUnavailableError):
        service.update_details(foreign.context, halden.id, names)

    swapped = UpdateCompanyDetailsCommand(also_known_as=("Quillmap", "HFRT"))
    assert service.update_details(owner.context, halden.id, swapped).also_known_as == (
        "Quillmap",
        "HFRT",
    )
    cleared = UpdateCompanyDetailsCommand(also_known_as=())
    assert service.update_details(owner.context, halden.id, cleared).also_known_as == ()
    assert found("How did HFRT grow?") == set()


def test_only_unused_companies_are_listed_and_deleted(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    foreign = persist_unclaimed_source(engine)
    halden, leftover, reviewed = (
        CompanyRow.from_domain(make_company(owner.context, name))
        for name in ("Halden Freight", "HFRT", "Osric")
    )
    hidden = CompanyRow.from_domain(make_company(foreign.context, "HFRT"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([halden, leftover, reviewed, hidden])
        session.flush()
        session.add_all(
            [
                make_link(owner, halden),
                SecCompanyGroupRow(
                    workspace_id=owner.context.workspace_id,
                    cik="0000000042",
                    company_id=reviewed.id,
                    reviewed_by=owner.context.user_id,
                    reviewed_at=halden.created_at,
                ),
            ]
        )
    factory = sessionmaker(engine)
    store = PostgresUnusedCompanies(factory)
    service = CompanyService(
        write_unit_of_work_factory=create_company_write_unit_of_work_factory(factory),
        read_unit_of_work_factory=create_company_read_unit_of_work_factory(factory),
    )

    def unused() -> list[UUID]:
        return [company.company_id for company in store.list_unused(owner.context).items]

    assert unused() == [leftover.id, reviewed.id]
    names = UpdateCompanyDetailsCommand(also_known_as=("HFRT",))
    with pytest.raises(CompanyNameConflictError):
        service.update_details(owner.context, halden.id, names)

    with pytest.raises(CompanyInUseError):
        store.delete(owner.context, halden.id)
    assert not store.delete(owner.context, hidden.id)
    assert store.delete(owner.context, leftover.id)
    assert not store.delete(owner.context, leftover.id)
    assert store.delete(owner.context, reviewed.id)
    assert unused() == []
    assert [item.company_id for item in store.list_unused(foreign.context).items] == [hidden.id]

    # The freed name is available, and a company with further names can be deleted too.
    assert service.update_details(owner.context, halden.id, names).also_known_as == ("HFRT",)
    service.update_details(
        foreign.context, hidden.id, UpdateCompanyDetailsCommand(also_known_as=("Quillmap",))
    )
    assert store.delete(foreign.context, hidden.id)


def test_document_company_writes_and_permanent_deletion_serialize(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    source = persist_unclaimed_source(engine)
    company = CompanyRow.from_domain(make_company(source.context))
    other_company = CompanyRow.from_domain(make_company(source.context, "Other company"))
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([company, other_company])
        retained = add_document(session, source.context)
        session.flush()
        retained_link = make_link(source, company)
        retained_link.document_id = retained.id
        session.add(retained_link)

    command = DeleteDocumentsCommand(document_ids=(source.document.id,))

    def competing_deletion() -> str | None:
        try:
            with Session(engine) as session, session.begin():
                session.execute(text("SET LOCAL lock_timeout = '200ms'"))
                PostgresDocumentDeletionRepository(session).request(
                    source.context, command, PURGE_TIME
                )
        except DBAPIError as error:
            return str(getattr(error.orig, "sqlstate", "unknown"))
        return None

    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as session, session.begin():
        session.add(make_link(source, company))
        session.flush()
        assert pool.submit(competing_deletion).result(timeout=5) == "55P03"

    with Session(engine) as session, session.begin():
        PostgresDocumentDeletionRepository(session).request(source.context, command, PURGE_TIME)

    with pytest.raises(IntegrityError) as caught, Session(engine) as session, session.begin():
        session.add(make_link(source, other_company))
    assert getattr(caught.value.orig, "sqlstate", None) == "23514"

    with pytest.raises(IntegrityError) as caught, Session(engine) as session, session.begin():
        session.execute(
            update(DocumentCompanyRow)
            .where(
                DocumentCompanyRow.workspace_id == source.context.workspace_id,
                DocumentCompanyRow.document_id == source.document.id,
            )
            .values(company_id=other_company.id)
        )
    assert getattr(caught.value.orig, "sqlstate", None) == "23514"

    with Session(engine) as session, session.begin():
        PostgresDocumentDeletionRepository(session).complete(
            source.context, source.document.id, PURGE_TIME
        )

    with Session(engine) as session:
        remaining = session.scalars(
            select(DocumentCompanyRow).where(
                DocumentCompanyRow.workspace_id == source.context.workspace_id
            )
        ).one()
        assert (remaining.document_id, remaining.company_id) == (retained.id, company.id)
        assert (
            SqlAlchemyCompanyRepository(session).get_by_id(source.context, company.id) is not None
        )


def test_empty_short_name_does_not_shadow_reviewed_issuer(
    integration_database_engine: Engine,
) -> None:
    engine = integration_database_engine
    owner = persist_unclaimed_source(engine)
    old = CompanyRow.from_domain(make_company(owner.context, "Alder"))
    current = CompanyRow.from_domain(make_company(owner.context, "Alder Platforms"))
    current.ticker = "ALDER"
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([old, current])
        session.flush()
        session.add(make_link(owner, current))
    reader = PostgresCompanyPriorityReader(sessionmaker(engine))
    docs = {owner.document.id}
    question = "Which projects did Alder mention in its Q3 2026 earnings call?"
    assert reader.resolve(owner.context, question, docs).document_ids == docs
    other = CompanyRow.from_domain(make_company(owner.context, "Alder Manufacturing"))
    other.ticker = "ALDER"
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add(other)
    assert not reader.resolve(owner.context, question, docs).document_ids
    with Session(engine) as session, session.begin():
        session.add(make_link(owner, old))
    assert reader.resolve(owner.context, question, docs).document_ids == docs
