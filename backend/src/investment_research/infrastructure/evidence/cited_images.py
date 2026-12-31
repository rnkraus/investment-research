"""Check and read the stored page image behind text that was read from an image."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from sqlalchemy import and_, select

from investment_research.infrastructure.database.session import SessionFactory
from investment_research.modules.documents.ports import (
    ObjectNotFoundError,
    ObjectStorage,
    ObjectStorageError,
)
from investment_research.modules.evidence.domain import EvidenceSpan
from investment_research.modules.identity.domain import WorkspaceContext
from investment_research.modules.processing.image_evidence import (
    ImageEvidenceMark,
    ImageEvidenceText,
    MarkedPageImage,
    image_storage_key,
)
from investment_research.modules.processing.image_evidence_persistence import ImageEvidenceRow
from investment_research.modules.processing.persistence import StructureBlockRow


@dataclass(frozen=True, slots=True)
class StoredCitedImageReader:
    """Return only an image that still matches the checksum of its evidence row."""

    sessions: SessionFactory
    storage: ObjectStorage

    def is_intact(self, context: WorkspaceContext, structure_block_id: UUID) -> bool:
        """Check the image before an answer uses its text. A storage failure only means no."""
        with self.sessions() as db:
            row = db.get(ImageEvidenceRow, (context.workspace_id, structure_block_id))
        try:
            return row is not None and self._image(context, row) is not None
        except ObjectStorageError, OSError:
            return False

    def read(self, context: WorkspaceContext, span: EvidenceSpan) -> MarkedPageImage | None:
        with self.sessions() as db:
            found = (
                db.execute(
                    select(ImageEvidenceRow, StructureBlockRow.text)
                    .join(
                        StructureBlockRow,
                        and_(
                            StructureBlockRow.workspace_id == ImageEvidenceRow.workspace_id,
                            StructureBlockRow.id == ImageEvidenceRow.structure_block_id,
                        ),
                    )
                    .where(
                        ImageEvidenceRow.workspace_id == context.workspace_id,
                        ImageEvidenceRow.structure_block_id == span.structure_block_id,
                        StructureBlockRow.document_version_id == span.document_version_id,
                    )
                )
                .tuples()
                .one_or_none()
            )
        if found is None:
            return None
        row, text = found
        marks = tuple(ImageEvidenceMark.model_validate(mark) for mark in row.marks)
        regions = ImageEvidenceText(text=text, marks=marks).regions(
            span.start_character, span.end_character
        )
        content = self._image(context, row) if regions else None
        if content is None:
            return None
        return MarkedPageImage(
            page_number=row.page_number,
            width=row.image_width,
            height=row.image_height,
            regions=regions,
            image_png=content,
        )

    def _image(self, context: WorkspaceContext, row: ImageEvidenceRow) -> bytes | None:
        key = image_storage_key(context.workspace_id, row.image_text_run_id, row.page_number)
        try:
            with self.storage.open(context, key) as stored:
                content = stored.read(row.image_bytes + 1)
        except ObjectNotFoundError:
            return None
        if len(content) != row.image_bytes or sha256(content).hexdigest() != row.image_sha256:
            return None
        return content
