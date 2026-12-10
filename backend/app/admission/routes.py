from fastapi import APIRouter
from app.api.dependencies import TokenSubject
from app.api.protected_route import ProtectedRoute
from app.admission.config import policy
from app.admission.service import quota
from app.core.recovery import registration_mode
router=APIRouter(route_class=ProtectedRoute)
@router.get('/api/v1/auth/policy')
def registration_policy():return {'registration':registration_mode(policy().registration)}
@router.get('/api/v1/admission/me')
def current_quota(subject:TokenSubject):return quota(subject)
