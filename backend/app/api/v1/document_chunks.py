"""Authorized generation summaries and version-bound chunk pagination."""
from uuid import UUID
from fastapi import APIRouter, Body, Query
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.chunking.errors import ChunkError
from app.schemas.document_chunk import ChunkRequest, ChunkSummary, ChunkPage
from app.services.document_chunks import generate_chunks, read_chunks

class ChunkRoute(ProtectedRoute):
    invalid_input_detail = "Invalid chunk input"
    failure_detail = "Chunk request failed"
    def error_response(self, error):
        if isinstance(error, ChunkError):
            return protected_error_response(error.status, error.code)
        return super().error_response(error)

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/documents/{document_id}/chunks",
    tags=["document chunks"], route_class=ChunkRoute)

@router.post("", response_model=ChunkSummary)
def generate(workspace_id: UUID, document_id: UUID, subject: TokenSubject, request: ChunkRequest | None = Body(default=None)):
    return generate_chunks(subject, workspace_id, document_id)

@router.get("", response_model=ChunkPage)
def read(workspace_id: UUID, document_id: UUID, subject: TokenSubject,
         offset: int = Query(default=0, ge=0, le=50000), limit: int = Query(default=10, ge=1, le=50),
         result_version: UUID | None = Query(default=None)):
    return read_chunks(subject, workspace_id, document_id, offset=offset, limit=limit, result_version=result_version)
