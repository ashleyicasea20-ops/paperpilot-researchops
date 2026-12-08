"""Authenticated search with an actual streamed-body byte limit."""
from uuid import UUID
from fastapi import APIRouter, Request
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.embeddings.errors import EmbeddingError
from app.schemas.semantic_search import SearchRequest, SearchResponse
from app.services.semantic_search import SearchError, search


class SearchRoute(ProtectedRoute):
    invalid_input_detail = "Invalid search input"
    failure_detail = "Search request failed"

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def limited(request: Request):
            size = 0
            body = bytearray()
            async for block in request.stream():
                size += len(block)
                if size > 16384:
                    return protected_error_response(413, "search_body_limit")
                # Store only the bounded body, before FastAPI parses JSON.
                body.extend(block)
            request._body = bytes(body)
            return await handler(request)
        return limited

    def error_response(self, error):
        if isinstance(error, (SearchError, EmbeddingError)):
            return protected_error_response(error.status, error.code)
        return super().error_response(error)


router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/search", tags=["semantic search"], route_class=SearchRoute)


@router.post("", response_model=SearchResponse)
def retrieve(workspace_id: UUID, subject: TokenSubject, request: SearchRequest):
    return search(subject, workspace_id, request)
