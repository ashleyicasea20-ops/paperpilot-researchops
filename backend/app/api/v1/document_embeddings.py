"""Authenticated embedding generation and safe metadata reads."""
from uuid import UUID
from fastapi import APIRouter,Body
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute,protected_error_response
from app.embeddings.errors import EmbeddingError
from app.schemas.document_embedding import EmbeddingRequest,EmbeddingSummary
from app.services.document_embeddings import generate_embeddings,read_embeddings

class EmbeddingRoute(ProtectedRoute):
    invalid_input_detail="Invalid embedding input"
    failure_detail="Embedding request failed"
    def error_response(self,error):
        if isinstance(error,EmbeddingError): return protected_error_response(error.status,error.code)
        return super().error_response(error)

router=APIRouter(prefix="/api/v1/workspaces/{workspace_id}/documents/{document_id}/embeddings",tags=["document embeddings"],route_class=EmbeddingRoute)

@router.post("",response_model=EmbeddingSummary)
def generate(workspace_id:UUID,document_id:UUID,subject:TokenSubject,request:EmbeddingRequest|None=Body(default=None)):
    return generate_embeddings(subject,workspace_id,document_id)

@router.get("",response_model=EmbeddingSummary)
def read(workspace_id:UUID,document_id:UUID,subject:TokenSubject):
    return read_embeddings(subject,workspace_id,document_id)
