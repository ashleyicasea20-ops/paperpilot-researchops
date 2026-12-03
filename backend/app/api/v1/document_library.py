"""Document metadata, safe descriptor streaming and outbox-backed deletion."""
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Query, Request, Response
from starlette.datastructures import MutableHeaders
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute, protected_error_response
from app.db.workspace_session import WorkspaceCommitUnknownError
from app.schemas.document_library import DocumentList, DocumentDetail
from app.services import document_library as library
from app.uploads.errors import UploadError


class LibraryRoute(ProtectedRoute):
    invalid_input_detail = "Invalid document input"
    failure_detail = "Document request failed"
    async def handle(self,scope,receive,send):
        resources=library.DownloadResources()
        scope.setdefault("state",{})["library_download_resources"]=resources
        async def private_send(message):
            if message["type"]=="http.response.start":
                headers=MutableHeaders(scope=message)
                if headers.get("content-type","").startswith("application/pdf"):
                    headers["Cache-Control"]="private, no-store"
            await send(message)
        try:
            await super().handle(scope,receive,private_send)
        finally:
            resources.close()

    def error_response(self,error):
        if isinstance(error,UploadError):
            return protected_error_response(error.status,error.detail)
        if isinstance(error,WorkspaceCommitUnknownError):
            return protected_error_response(503,"Document delete commit outcome is unknown; read status before retrying")
        return super().error_response(error)


router = APIRouter(prefix="/api/v1/workspaces/{workspace_id}/documents",tags=["document library"],route_class=LibraryRoute)


@router.get("",response_model=DocumentList)
def listing(workspace_id:UUID,subject:TokenSubject,
            limit:Annotated[int,Query(ge=1,le=100)]=20,
            offset:Annotated[int,Query(ge=0,le=library.MAX_OFFSET)]=0):
    return library.list_documents(subject,workspace_id,limit,offset)


@router.get("/{document_id}",response_model=DocumentDetail)
def detail(workspace_id:UUID,document_id:UUID,subject:TokenSubject):
    return library.get_document(subject,workspace_id,document_id)


@router.get("/{document_id}/download",response_class=Response)
def download(workspace_id:UUID,document_id:UUID,subject:TokenSubject,request:Request):
    return library.download_document(subject,workspace_id,document_id,request.state.library_download_resources)


@router.delete("/{document_id}",status_code=204,response_class=Response)
def remove(workspace_id:UUID,document_id:UUID,subject:TokenSubject):
    library.delete_document(subject,workspace_id,document_id)
    return Response(status_code=204)
