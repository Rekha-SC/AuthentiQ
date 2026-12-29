"""
connector_api.py — the employer's read-only REST API, built with FastAPI.

One app per employer. It is a thin web layer over ConnectorService: it checks the
API key, turns JSON into Python and back, and turns errors into HTTP status codes.
All the rules live in ConnectorService, so the MCP server behaves exactly the same.

Endpoints (all need  X-API-Key: <key>  and  X-Consent-Token: <token>  except /health):
    GET  /health                                    is the connector running?
    GET  /v1/sealed-records/{authentiq_id}          field hashes + both signatures
    POST /v1/sealed-records/{authentiq_id}/compare  {"field_hashes": {...}} -> match / mismatch per field
    POST /v1/sealed-records/{authentiq_id}/identity {"pan_hash": "..."}    -> identity_match true / false

Status codes:
    200 answered   401 missing or wrong API key   403 no valid consent token
    404 no such sealed record   422 malformed request

FastAPI also builds interactive documentation automatically at /docs.
"""
from fastapi import Depends, FastAPI, HTTPException, Request, Security
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel

from employer_node.consent_check import ConsentTokenError
from employer_node.connector_service import ConnectorService, InvalidRequestError


# Declared as a security scheme, so /docs shows an "Authorize" button for the key.
API_KEY_HEADER = APIKeyHeader(name="X-API-Key", auto_error=False)
CONSENT_TOKEN_HEADER = APIKeyHeader(name="X-Consent-Token", auto_error=False)


class SealedRecord(BaseModel):
    authentiq_id: str
    issuer_code: str
    key_id: str
    issued_at: str
    field_hashes: dict[str, str]
    record_hash: str
    classical_signature: str
    post_quantum_signature: str


class CompareRequest(BaseModel):
    field_hashes: dict[str, str]


class CompareResult(BaseModel):
    authentiq_id: str
    field_results: dict[str, str]
    all_match: bool


class IdentityRequest(BaseModel):
    pan_hash: str


class IdentityResult(BaseModel):
    authentiq_id: str
    identity_match: bool


def found_or_404(answer: dict | None) -> dict:
    """Same reply for 'never issued' and 'unknown', so callers cannot probe which IDs exist."""
    if answer is None:
        raise HTTPException(status_code=404, detail="No sealed record for this AuthentiQ ID")
    return answer


def create_app(company_code: str, database_path=None) -> FastAPI:
    service = ConnectorService(company_code, database_path)
    app = FastAPI(title=f"{company_code} employer connector",
                  description="Read-only answers about sealed AuthentiQ records. Never returns personal data.")

    def require_api_key(request: Request, presented_api_key: str | None = Security(API_KEY_HEADER)) -> None:
        if not service.is_authorised(presented_api_key):
            service.log_access(request.url.path, None, "refused_bad_key")
            raise HTTPException(status_code=401, detail="Missing or invalid API key")

    @app.exception_handler(InvalidRequestError)
    async def invalid_request(request: Request, error: InvalidRequestError):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    @app.exception_handler(ConsentTokenError)
    async def no_consent(request: Request, error: ConsentTokenError):
        """403 = we know it is AuthentiQ (valid key), but this check is not allowed."""
        return JSONResponse(status_code=403, content={"detail": str(error)})

    @app.middleware("http")
    async def no_caching(request: Request, call_next):
        """Answers are about real people: no browser or proxy may keep a copy."""
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/health")
    def health() -> dict:
        return {"company_code": company_code, "status": "ok"}

    @app.get("/v1/sealed-records/{authentiq_id}", response_model=SealedRecord, dependencies=[Depends(require_api_key)])
    def get_sealed_record(authentiq_id: str, consent_token: str | None = Security(CONSENT_TOKEN_HEADER)):
        return found_or_404(service.get_sealed_record(authentiq_id, consent_token))

    @app.post("/v1/sealed-records/{authentiq_id}/compare", response_model=CompareResult,
              dependencies=[Depends(require_api_key)])
    def compare_fields(authentiq_id: str, compare_request: CompareRequest,
                       consent_token: str | None = Security(CONSENT_TOKEN_HEADER)):
        return found_or_404(service.compare_fields(authentiq_id, compare_request.field_hashes, consent_token))

    @app.post("/v1/sealed-records/{authentiq_id}/identity", response_model=IdentityResult,
              dependencies=[Depends(require_api_key)])
    def check_identity(authentiq_id: str, identity_request: IdentityRequest,
                       consent_token: str | None = Security(CONSENT_TOKEN_HEADER)):
        return found_or_404(service.check_identity(authentiq_id, identity_request.pan_hash, consent_token))

    return app
