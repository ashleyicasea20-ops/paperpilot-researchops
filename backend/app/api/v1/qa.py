"""Authenticated, bounded RAG question answering route."""
from uuid import UUID
from fastapi import APIRouter, Request
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.embeddings.errors import EmbeddingError
from app.services.semantic_search import SearchError
from app.services.qa import answer_question
from app.schemas.qa import QARequest, QAResponse


class QARoute(ProtectedRoute):
    invalid_input_detail = 'Invalid question input'
    failure_detail = 'Question answering failed'

    def get_route_handler(self):
        handler=super().get_route_handler()
        async def limited(request: Request):
            body=bytearray()
            async for block in request.stream():
                if len(body)+len(block)>16384:
                    return protected_error_response(413,'qa_body_limit')
                body.extend(block)
            request._body=bytes(body)
            return await handler(request)
        return limited

    def error_response(self,error):
        if isinstance(error,(EmbeddingError,SearchError)):
            return protected_error_response(error.status,error.code)
        return super().error_response(error)


router=APIRouter(prefix='/api/v1/workspaces/{workspace_id}/qa',tags=['question answering'],route_class=QARoute)


@router.post('',response_model=QAResponse)
def qa(workspace_id: UUID,subject: TokenSubject,request: QARequest):
    return answer_question(subject,workspace_id,request)
