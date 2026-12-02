"""Short DB transactions surrounding a connection-free streaming phase."""
import logging
from uuid import UUID
import anyio
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from app.core.authorization import Permission
from app.db.session import auth_read_session
from app.db.workspace_session import workspace_write_session, WorkspaceCommitUnknownError
from app.models import Document, FileCleanupTask
from app.schemas.document import DocumentResponse
from app.services.workspace_access import require_workspace_permission, lock_workspace_permission
from app.uploads.config import get_upload_settings
from app.uploads.errors import DuplicateDocument, DocumentCommitUnknown, InvalidUpload, UploadError, UploadTooLarge, StorageUnavailable
from app.uploads.multipart import CHUNK_BYTES, PdfMultipart
from app.uploads.pdf_validation import validate_pdf
from app.uploads.storage import open_storage

logger = logging.getLogger(__name__)


def authorize_upload(subject, workspace_id):
    with auth_read_session() as session:
        require_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_CREATE)


def create_intent(key):
    with workspace_write_session() as session:
        session.add(FileCleanupTask(storage_key=key))
        session.flush()
        if session.scalar(select(Document.id).where(Document.storage_key == key)) is not None:
            raise StorageUnavailable()


def _duplicate(error, dialect):
    original = error.orig
    if dialect == "postgresql":
        return getattr(original, "sqlstate", None) == "23505" and getattr(getattr(original, "diag", None), "constraint_name", None) == "uq_documents_workspace_id_sha256"
    return dialect == "sqlite" and getattr(original, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE" and str(original) == "UNIQUE constraint failed: documents.workspace_id, documents.sha256"


def commit_document(subject, workspace_id, key, parsed):
    try:
        with workspace_write_session() as session:
            lock_workspace_permission(session, subject, workspace_id, Permission.RESOURCE_CREATE)
            intent = session.scalar(select(FileCleanupTask).where(FileCleanupTask.storage_key == key).with_for_update())
            if intent is None:
                raise UploadError()
            document = Document(workspace_id=workspace_id, uploader_id=subject, storage_key=key,
                                original_filename=parsed.filename, file_size=parsed.size,
                                sha256=parsed.digest.hexdigest(), status="pending")
            session.add(document)
            try:
                session.flush()
            except IntegrityError as error:
                if _duplicate(error, session.get_bind().dialect.name):
                    raise DuplicateDocument() from None
                raise
            response = DocumentResponse.model_validate(document)
            session.delete(intent)
        return response
    except WorkspaceCommitUnknownError:
        raise DocumentCommitUnknown() from None


async def upload_document(request, subject: UUID, workspace_id: UUID):
    await run_in_threadpool(authorize_upload, subject, workspace_id)
    settings = get_upload_settings()
    if len(request.headers.getlist("content-type")) != 1 or len(request.headers.getlist("content-length")) > 1:
        raise InvalidUpload()
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isdecimal():
            raise InvalidUpload()
        # Bound the length field itself before Python integer conversion.
        if len(length) > 20 or int(length) > settings.max_request_bytes:
            raise UploadTooLarge()
    key = None
    try:
        with open_storage(settings) as storage:
            lease = await run_in_threadpool(storage.begin)
            key = lease.key
            try:
                # Acknowledged durable candidate exists before any data file.
                await run_in_threadpool(create_intent, key)
                await run_in_threadpool(lease.start)
                parsed = PdfMultipart(request.headers["content-type"], lease, settings)
                total = 0
                with anyio.fail_after(settings.upload_timeout_seconds):
                    async for chunk in request.stream():
                        total += len(chunk)
                        if total > settings.max_request_bytes:
                            raise UploadTooLarge()
                        for offset in range(0, len(chunk), CHUNK_BYTES):
                            await run_in_threadpool(parsed.parser.write, chunk[offset:offset + CHUNK_BYTES])
                await run_in_threadpool(parsed.finish)
                await run_in_threadpool(lease.seal)
                await run_in_threadpool(validate_pdf, lease.fd, settings)
                await run_in_threadpool(lease.publish)
                return await run_in_threadpool(commit_document, subject, workspace_id, key, parsed)
            finally:
                lease.close()
    except (WorkspaceCommitUnknownError, DocumentCommitUnknown):
        # Never delete inline after an unacknowledged commit. Maintenance locks
        # the durable candidate before checking references/transaction outcome.
        raise DocumentCommitUnknown() from None
    except BaseException as error:
        if key is not None:
            try:
                from app.services.storage_maintenance import reconcile_key
                await run_in_threadpool(reconcile_key, settings, key)
            except Exception:
                logger.warning("Deferred upload cleanup")
        if isinstance(error, (ClientDisconnect, TimeoutError)):
            raise InvalidUpload() from None
        from python_multipart.exceptions import MultipartParseError
        if isinstance(error, MultipartParseError):
            # This pinned parser emits a fixed limit code as its message; do
            # not echo arbitrary parser diagnostics into the public contract.
            if str(error) == "Maximum header size exceeded":
                raise UploadTooLarge() from None
            raise InvalidUpload() from None
        raise
