"""Registration endpoint with a boundary covering validation and dependencies."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import ValidationError
from sqlalchemy.orm import Session
from starlette.exceptions import HTTPException

from app.api.request_errors import is_fastapi_body_parse_error
from app.db.session import REGISTRATION_COMMITTED, get_db_session, is_database_unavailable
from app.schemas.auth import RegisterRequest, UserResponse
from app.services.registration import (
    EmailAlreadyRegistered, RegistrationFailed, RegistrationUnavailable,
    register_user,
)


class InvalidRegistrationInput(Exception):
    """A registration input error without its sensitive validation payload."""


class RegistrationRoute(APIRoute):
    """Never echo validation inputs/ctx/msg or leak dependency exceptions.

    Returning a response here prevents sensitive errors reaching the server's
    unhandled-error logger. Other routes retain their existing error behavior.
    """

    async def handle(self, scope, receive, send):
        # FastAPI closes even function-scoped dependencies outside the inner
        # request handler. Protect that cleanup path as well as the endpoint.
        started = False
        failure_response = None

        async def tracked_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await super().handle(scope, receive, tracked_send)
        except Exception as exc:
            # Classify operation errors only after function-scoped dependencies
            # finish, so cleanup cannot overwrite an already selected response.
            from app.admission.config import AdmissionError
            if isinstance(exc, AdmissionError):
                code, detail = exc.status, exc.code
            elif isinstance(exc, InvalidRegistrationInput):
                code, detail = 422, "Invalid registration input"
            elif isinstance(exc, EmailAlreadyRegistered):
                code, detail = 409, "Email is already registered"
            elif isinstance(exc, (RegistrationUnavailable, ValidationError)) or is_database_unavailable(exc):
                code, detail = 503, "Database is unavailable"
            else:
                code, detail = 500, "Registration failed"
            failure_response = JSONResponse(status_code=code, content={"detail": detail})
        if failure_response is not None:
            if started:
                # Do not expose the original exception if transport failed after
                # headers. Sending a second response would violate ASGI.
                raise RuntimeError("Registration response interrupted") from None
            await failure_response(scope, receive, send)

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def safe_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError:
                failure = InvalidRegistrationInput()
            except HTTPException as exc:
                if not is_fastapi_body_parse_error(exc):
                    raise
                cause = exc.__cause__
                if isinstance(cause, (UnicodeDecodeError, RecursionError)):
                    failure = InvalidRegistrationInput()
                elif isinstance(cause, RuntimeError):
                    failure = RegistrationFailed()
                else:
                    raise
            # Let dependencies see the failure before the outer boundary sends
            # a response. No original input or exception context escapes.
            raise failure from None

        return safe_handler


router = APIRouter(prefix="/api/v1/auth", tags=["auth"], route_class=RegistrationRoute)


@router.post(
    "/register", status_code=201, response_model=UserResponse,
    responses={409: {"description": "Email is already registered"},
               422: {"description": "Invalid registration input"},
               503: {"description": "Database is unavailable"},
               500: {"description": "Registration failed"}},
)
def register(
    request: RegisterRequest,
    session: Annotated[Session, Depends(get_db_session, scope="function")],
) -> UserResponse:
    response = register_user(session, request)
    session.info[REGISTRATION_COMMITTED] = True
    return response
