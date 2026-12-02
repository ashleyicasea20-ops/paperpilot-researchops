"""Single-file PDF upload; multipart is parsed only after authorization."""
from uuid import UUID
from fastapi import APIRouter, Request
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.schemas.document import DocumentResponse
from app.services.document_uploads import upload_document
from app.uploads.errors import UploadError

class DocumentRoute(ProtectedRoute):
    invalid_input_detail = "Invalid upload input"
    failure_detail = "Document upload failed"
    def error_response(self, error):
        if isinstance(error, UploadError):
            return protected_error_response(error.status, error.detail)
        return super().error_response(error)

router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/documents", tags=["documents"], route_class=DocumentRoute)

@router.post("", status_code=201, response_model=DocumentResponse,
    responses={401:{"description":"Invalid access token"},403:{"description":"Insufficient workspace permissions"},404:{"description":"Workspace not found"},409:{"description":"Document already exists"},413:{"description":"Upload limit exceeded"},415:{"description":"Invalid or unsupported PDF"},422:{"description":"Invalid upload input"},503:{"description":"Database/storage unavailable or commit outcome unknown"},500:{"description":"Document upload failed"}},
    openapi_extra={"requestBody":{"required":True,"content":{"multipart/form-data":{"schema":{"type":"object","required":["file"],"properties":{"file":{"type":"string","format":"binary"}},"additionalProperties":False}}}}})
async def upload(request: Request, workspace_id: UUID, subject: TokenSubject):
    return await upload_document(request, subject, workspace_id)
