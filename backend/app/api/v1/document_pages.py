"""Explicit synchronous parse and authorized, bounded physical-page reads."""
from uuid import UUID
from fastapi import APIRouter, Query
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.schemas.document_parse import DocumentParseResponse, DocumentPagesResponse
from app.services.document_parsing import parse_document, read_pages
from app.uploads.errors import UploadError


class DocumentParsingRoute(ProtectedRoute):
    invalid_input_detail = "Invalid document parse input"
    failure_detail = "Document parsing failed"

    def error_response(self, error):
        if isinstance(error, UploadError):
            return protected_error_response(error.status, error.detail)
        return super().error_response(error)


router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/documents/{document_id}",
                   tags=["document parsing"], route_class=DocumentParsingRoute)


@router.post("/parse", response_model=DocumentParseResponse,
             responses={401: {"description": "Invalid access token"},
                        403: {"description": "Insufficient workspace permissions"},
                        404: {"description": "Workspace not found"},
                        409: {"description": "Parsing busy or superseded"},
                        503: {"description": "Unavailable or commit outcome unknown"}})
def parse(workspace_id: UUID, document_id: UUID, subject: TokenSubject):
    return parse_document(subject, workspace_id, document_id)


@router.get("/pages", response_model=DocumentPagesResponse)
def pages(workspace_id: UUID, document_id: UUID, subject: TokenSubject,
          after_page: int = Query(default=0, ge=0, le=10000),
          limit: int = Query(default=10, ge=1, le=20)):
    return read_pages(subject, workspace_id, document_id, after_page=after_page, limit=limit)
