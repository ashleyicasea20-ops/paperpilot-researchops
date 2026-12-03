"""Import all models to register the complete schema on Base.metadata.

Alembic may import this package before using Base.metadata as its target.
No engine, connection, or schema creation is performed here.
"""

from app.models.document_chunk import DocumentChunk, DocumentChunkGeneration
from app.models.file_cleanup_task import FileCleanupTask
from app.models.document import Document
from app.models.document_page import DocumentPage
from app.models.user import User
from app.models.workspace import Workspace
from app.models.workspace_member import WorkspaceMember

__all__ = ["DocumentChunk", "DocumentChunkGeneration", "DocumentPage", "FileCleanupTask", "Document", "User", "Workspace", "WorkspaceMember"]
