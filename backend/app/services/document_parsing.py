"""Filesystem lease -> short authorization/document transactions -> bounded worker.

An idle OS lease permits reclaiming processing regardless of age. The new run
UUID fences late publishers. Document row locks resolve earlier unknown commits
before ready reuse or deletion of obsolete, unpublished pages.
"""
import os
from uuid import uuid4
from sqlalchemy import delete, insert, select
from app.core.authorization import Permission
from app.db.session import auth_read_session
from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
from app.models import Document, DocumentPage
from app.schemas.document_parse import DocumentParseResponse, DocumentPageResponse, DocumentPagesResponse
from app.services.workspace_access import require_workspace_permission, lock_workspace_permission, WorkspaceNotFound
from app.uploads.config import get_upload_settings
from app.uploads.storage import open_storage, LeaseBusy
from app.parsing.config import get_parse_settings
from app.parsing.errors import ExtractionFailed, ParseBusy, ParseCommitUnknown, ParseSuperseded, ParseResultUnavailable
from app.parsing.extraction import extract_pdf
from app.parsing.protocol import ERROR_CODES, PARSER_VERSION


def _document(session, workspace_id, document_id, *, lock=False):
    query = select(Document).where(Document.id == document_id, Document.workspace_id == workspace_id)
    if lock:
        query = query.with_for_update(of=Document)
    row = session.scalar(query)
    if row is None:
        raise WorkspaceNotFound()
    return row


def _ready(row):
    # Legacy 04A/04B rows could legally have ready without extraction metadata.
    # Never reuse that status as proof of complete text or report it as no_text.
    return (row.status == "ready" and row.parse_page_count is not None
            and row.parse_page_count >= 1 and row.parse_has_text is not None
            and bool(row.parse_version) and row.parse_run_id is not None
            and row.parse_error is None)


def _response(row):
    if row.status == "ready" and not _ready(row):
        raise ParseResultUnavailable()
    outcome = "unavailable"
    if row.status == "ready":
        outcome = "extracted" if row.parse_has_text else "no_text"
    return DocumentParseResponse(
        id=row.id, workspace_id=row.workspace_id, status=row.status,
        page_count=row.parse_page_count, has_text=row.parse_has_text,
        parser_version=row.parse_version, error_code=row.parse_error,
        text_outcome=outcome,
        ocr_recommended=row.status == "ready" and row.parse_has_text is False,
    )


def claim_parse(subject, workspace_id, document_id, key):
    # Caller already owns the filesystem lease. Never claim from a timestamp.
    with workspace_write_session() as session:
        lock_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_UPDATE)
        row = _document(session, workspace_id, document_id, lock=True)
        if row.storage_key != key:
            raise ParseSuperseded()
        if _ready(row):
            return None, _response(row), row.file_size, row.sha256
        token = uuid4()
        # Locking resolves any earlier commit before touching obsolete results.
        session.execute(delete(DocumentPage).where(DocumentPage.document_id == document_id))
        row.status = "processing"
        row.parse_run_id = token
        row.parse_page_count = row.parse_has_text = row.parse_error = None
        row.parse_version = PARSER_VERSION
        return token, _response(row), row.file_size, row.sha256


def publish_parse(subject, workspace_id, document_id, key, token, result=None, error_code=None):
    with workspace_write_session() as session:
        lock_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_UPDATE)
        row = _document(session, workspace_id, document_id, lock=True)
        if row.storage_key != key or row.status != "processing" or row.parse_run_id != token:
            raise ParseSuperseded()
        if result is not None:
            if not result.pages or result.parser_version != PARSER_VERSION:
                raise ExtractionFailed("internal_error")
            # Publication and ready share this transaction; a flush error rolls
            # back every page. A late run never reaches this insertion.
            session.execute(insert(DocumentPage), [
                {"document_id": document_id, "page_number": number, "text": text}
                for number, text in enumerate(result.pages, 1)
            ])
            row.parse_page_count = len(result.pages)
            row.parse_has_text = result.has_text
            row.parse_error = None
            row.parse_version = result.parser_version
            row.status = "ready"
        else:
            row.status = "failed"
            row.parse_page_count = row.parse_has_text = None
            row.parse_error = error_code if error_code in ERROR_CODES else "internal_error"
        session.flush()
        return _response(row)


def parse_document(subject, workspace_id, document_id):
    with auth_read_session() as session:
        require_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_UPDATE)
        row = _document(session, workspace_id, document_id)
        key = row.storage_key
        if _ready(row):
            return _response(row)
    storage_settings, parse_settings = get_upload_settings(), get_parse_settings()
    try:
        with open_storage(storage_settings) as storage:
            with storage.lease(key):
                token, response, size, sha = claim_parse(subject, workspace_id, document_id, key)
                if token is None:
                    return response
                fd = None
                result, error_code = None, None
                try:
                    try:
                        fd = storage.tree.open(key + ".pdf")
                        if os.fstat(fd).st_size != size:
                            raise OSError("Changed object")
                    except OSError:
                        raise ExtractionFailed("storage_error") from None
                    result = extract_pdf(fd, sha, parse_settings)
                except ExtractionFailed as error:
                    error_code = error.code
                finally:
                    if fd is not None:
                        os.close(fd)
                return publish_parse(subject, workspace_id, document_id, key, token, result, error_code)
    except LeaseBusy:
        raise ParseBusy() from None
    except WorkspaceCommitUnknownError:
        # Keep committed pages or processing intact. No compensating delete or
        # blind failed update can determine an unacknowledged commit outcome.
        raise ParseCommitUnknown() from None


def read_pages(subject, workspace_id, document_id, *, after_page=0, limit=10):
    if not 0 <= after_page <= 10000 or not 1 <= limit <= 20:
        raise ValueError("Invalid page cursor")
    with auth_read_session() as session:
        require_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_READ)
        row = _document(session, workspace_id, document_id)
        response = _response(row)
        pages = []
        if row.status == "ready":
            pages = list(session.scalars(select(DocumentPage).where(
                DocumentPage.document_id == document_id,
                DocumentPage.page_number > after_page,
            ).order_by(DocumentPage.page_number).limit(limit + 1)))
        selected = pages[:limit]
        return DocumentPagesResponse(**response.model_dump(),
            pages=[DocumentPageResponse(page_number=page.page_number, text=page.text) for page in selected],
            after_page=after_page, limit=limit,
            next_page=selected[-1].page_number if len(pages) > limit else None)
