"""Scoped metadata, durable deletion and descriptor-owned download streams."""
from contextlib import ExitStack
import os
from threading import Lock
from urllib.parse import quote
from sqlalchemy import delete, func, select
from starlette.responses import StreamingResponse
from app.core.authorization import Permission
from app.db.session import auth_read_session
from app.db.workspace_session import workspace_write_session
from app.models import Document
from app.schemas.document_library import DocumentSummary, DocumentDetail, DocumentList
from app.services.file_cleanup import enqueue_cleanup
from app.services.workspace_access import require_workspace_permission, lock_workspace_permission, WorkspaceNotFound
from app.uploads.config import get_upload_settings
from app.uploads.errors import UploadError, StorageUnavailable
from app.uploads.storage import open_storage, LeaseBusy

PUBLIC = ("id","workspace_id","uploader_id","original_filename","file_size","sha256","status","created_at","updated_at")
MAX_OFFSET = 100000


class DocumentFileUnavailable(UploadError):
    status = 503
    detail = "Document file is unavailable"


class DocumentFileBusy(UploadError):
    status = 409
    detail = "Document file is busy; retry later"


def _row(session, workspace_id, document_id, *, locked=False):
    statement = select(Document).where(Document.workspace_id==workspace_id, Document.id==document_id)
    if locked:
        statement = statement.with_for_update(of=Document)
    row = session.scalar(statement)
    if row is None:
        raise WorkspaceNotFound()
    return row


def _summary(row):
    return DocumentSummary(**{name:getattr(row,name) for name in PUBLIC})


def _detail(row):
    has_text = row.parse_has_text if row.status=="ready" else None
    outcome = "extracted" if has_text is True else "no_text" if has_text is False else "unavailable"
    return DocumentDetail(**_summary(row).model_dump(),page_count=row.parse_page_count,
        has_text=has_text,parser_version=row.parse_version,error_code=row.parse_error,
        text_outcome=outcome,ocr_recommended=has_text is False)


def list_documents(subject, workspace_id, limit=20, offset=0):
    if not 1<=limit<=100 or not 0<=offset<=MAX_OFFSET:
        raise ValueError("Invalid document pagination")
    with auth_read_session() as session:
        require_workspace_permission(session,subject,workspace_id,Permission.RESOURCE_READ)
        total = session.scalar(select(func.count()).select_from(Document).where(Document.workspace_id==workspace_id))
        rows = session.scalars(select(Document).where(Document.workspace_id==workspace_id)
            .order_by(Document.created_at.desc(),Document.id.desc()).limit(limit).offset(offset))
        return DocumentList(items=[_summary(row) for row in rows],total=total,limit=limit,offset=offset,
                            has_more=offset+limit<total)


def get_document(subject, workspace_id, document_id):
    with auth_read_session() as session:
        require_workspace_permission(session,subject,workspace_id,Permission.RESOURCE_READ)
        return _detail(_row(session,workspace_id,document_id))


def delete_document(subject, workspace_id, document_id):
    # No filesystem lease/configuration here: never wait for a lease while
    # holding database locks. An admitted download may finish after this commit.
    with workspace_write_session() as session:
        lock_workspace_permission(session,subject,workspace_id,Permission.RESOURCE_DELETE)
        row = _row(session,workspace_id,document_id,locked=True)
        enqueue_cleanup(session,[row.storage_key])
        result = session.execute(delete(Document).where(Document.id==document_id,Document.workspace_id==workspace_id))
        if result.rowcount != 1:
            raise WorkspaceNotFound()


class DownloadResources:
    """Close-on-register ownership also covers cancellation during preparation."""
    def __init__(self):
        self._stack = ExitStack()
        self._lock = Lock()
        self._closed = False

    def enter_context(self, context):
        value = context.__enter__()
        with self._lock:
            closed = self._closed
            if not closed:
                self._stack.push(context)
        if closed:
            context.__exit__(None, None, None)
            raise DocumentFileUnavailable()
        return value

    def callback(self, callback, *args):
        with self._lock:
            closed = self._closed
            if not closed:
                self._stack.callback(callback, *args)
        if closed:
            callback(*args)
            raise DocumentFileUnavailable()

    def close(self):
        with self._lock:
            self._closed = True
            resources = self._stack.pop_all()
        resources.close()


class ManagedDownload(StreamingResponse):
    """Response owns resources even if its iterator never starts or send fails."""
    def __init__(self, stack, fd, size, filename):
        self._resources = stack
        def chunks():
            remaining = size
            while remaining:
                chunk = os.read(fd,min(65536,remaining))
                if not chunk:
                    raise OSError("Document transfer interrupted")
                remaining -= len(chunk)
                yield chunk
        # ASCII fallback plus RFC 5987 UTF-8 name. Percent-encoding also makes
        # legacy CR/LF, quotes and separators inert in response headers.
        disposition = "attachment; filename=\"document.pdf\"; filename*=UTF-8''" + quote(filename,safe="")
        super().__init__(chunks(),media_type="application/pdf",headers={
            "Content-Length":str(size),"Content-Disposition":disposition,
            "Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff",
        })

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope,receive,send)
        finally:
            # Synchronous local handle closure has no cancellation await point.
            # ExitStack also closes all remaining handles if one close fails.
            self._resources.close()


def download_document(subject, workspace_id, document_id, resources=None):
    with auth_read_session() as session:
        require_workspace_permission(session,subject,workspace_id,Permission.RESOURCE_READ)
        key = _row(session,workspace_id,document_id).storage_key
    stack = resources if resources is not None else DownloadResources()
    try:
        storage = stack.enter_context(open_storage(get_upload_settings()))
        stack.enter_context(storage.lease(key))
        with auth_read_session() as session:
            require_workspace_permission(session,subject,workspace_id,Permission.RESOURCE_READ)
            # Short shared Document lock admits/open-pins the file before a
            # concurrent DELETE can commit. Released before any response bytes.
            row = session.scalar(select(Document).where(Document.id==document_id,Document.workspace_id==workspace_id)
                                 .with_for_update(read=True,of=Document))
            if row is None:
                raise WorkspaceNotFound()
            if row.storage_key != key:
                raise DocumentFileUnavailable()
            fd = storage.tree.open(key+".pdf")
            stack.callback(os.close,fd)
            if os.fstat(fd).st_size != row.file_size:
                raise DocumentFileUnavailable()
            size,filename = row.file_size,row.original_filename
        return ManagedDownload(stack,fd,size,filename)
    except BaseException as error:
        stack.close()
        if isinstance(error,LeaseBusy):
            raise DocumentFileBusy() from None
        if isinstance(error,(OSError,StorageUnavailable)):
            raise DocumentFileUnavailable() from None
        raise
