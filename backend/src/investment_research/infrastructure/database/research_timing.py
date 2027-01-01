"""Read the phase boundaries of one workspace's answers in a single batch."""

from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.operations.timing import RequestWindow
from investment_research.modules.research.persistence import AnswerRow
from investment_research.modules.search.persistence import RetrievalRunRow


@dataclass(frozen=True, slots=True)
class PostgresResearchTimings:
    sessions: SessionFactory

    def __call__(
        self, context: WorkspaceContext, request_ids: Collection[UUID]
    ) -> dict[UUID, RequestWindow]:
        if not request_ids:
            return {}
        run = RetrievalRunRow
        answer = AnswerRow
        statement = (
            select(run.research_request_id, run.started_at, run.completed_at, answer.completed_at)
            .outerjoin(
                answer,
                and_(
                    answer.workspace_id == run.workspace_id,
                    answer.research_request_id == run.research_request_id,
                    answer.retrieval_run_id == run.id,
                ),
            )
            .where(
                run.workspace_id == context.workspace_id, run.research_request_id.in_(request_ids)
            )
        )
        result: dict[UUID, RequestWindow] = {}
        ambiguous: set[UUID] = set()
        try:
            with self.sessions() as session:
                for key, start, retrieved, answered in session.execute(statement).tuples():
                    # Ledger calls are request-scoped. Never assign them to an arbitrary version.
                    if key in result:
                        ambiguous.add(key)
                    result[key] = RequestWindow(start, retrieved, answered)
        except SQLAlchemyError:
            # Optional diagnostics must not hide existing usage or interrupt the answer.
            return {}
        return {key: window for key, window in result.items() if key not in ambiguous}
