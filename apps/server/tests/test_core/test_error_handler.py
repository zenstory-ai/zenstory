"""Tests for global error handlers (APIException, HTTPException, RequestValidationError, generic Exception)."""

import logging

import pytest
from fastapi import APIRouter, Body, HTTPException
from httpx import AsyncClient
from pydantic import BaseModel, Field, field_validator

from core.error_codes import ErrorCode
from core.error_handler import APIException
from tests._factories import make_authed_user, temp_routes


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "exc", "expected_status", "expected_code"),
    [
        ("/test-api-exc-project", APIException(error_code=ErrorCode.PROJECT_NOT_FOUND, status_code=404), 404, "ERR_PROJECT_NOT_FOUND"),
        ("/test-api-exc-file", APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404), 404, "ERR_FILE_NOT_FOUND"),
        ("/test-api-exc-detail", APIException(error_code=ErrorCode.FILE_NOT_FOUND, status_code=404, detail="legacy"), 404, "ERR_FILE_NOT_FOUND"),
        ("/test-api-exc-headers", APIException(error_code=ErrorCode.AUTH_TOKEN_EXPIRED, status_code=401, headers={"X-Custom-Header": "v"}), 401, "ERR_AUTH_TOKEN_EXPIRED"),
    ],
)
async def test_api_exception_handler(client: AsyncClient, db_session, caplog, path, exc, expected_status, expected_code):
    _, headers = make_authed_user(db_session)
    router = APIRouter()

    @router.get(path)
    async def _route():
        raise exc

    with temp_routes(*router.routes), caplog.at_level(logging.WARNING):
        resp = await client.get(path, headers=headers)

    assert resp.status_code == expected_status
    assert resp.json()["detail"] == expected_code
    assert resp.json()["error_code"] == expected_code
    assert any(
        "APIException raised" in r.message and r.custom_fields.get("error_code") == expected_code
        for r in caplog.records
    )


@pytest.mark.asyncio
async def test_http_exception_handler_and_format_consistency(client: AsyncClient, db_session, caplog):
    _, headers = make_authed_user(db_session)
    router = APIRouter()

    @router.get("/test-http-exc")
    async def _http_exc():
        raise HTTPException(status_code=403, detail="Forbidden access")

    @router.get("/test-api-401")
    async def _api_exc():
        raise APIException(error_code=ErrorCode.AUTH_UNAUTHORIZED, status_code=401)

    with temp_routes(*router.routes), caplog.at_level(logging.WARNING):
        r_http = await client.get("/test-http-exc", headers=headers)
        r_api = await client.get("/test-api-401", headers=headers)

    assert r_http.status_code == 403
    assert r_http.json()["detail"] == "Forbidden access" and "error_code" not in r_http.json()
    assert any(
        "HTTPException raised" in r.message and "Forbidden access" in r.custom_fields.get("detail", "")
        for r in caplog.records
    )
    assert r_api.status_code == 401 and {"detail", "error_code"} <= set(r_api.json())


@pytest.mark.asyncio
async def test_validation_exception_handlers(client: AsyncClient, db_session, caplog):
    _, headers = make_authed_user(db_session)
    router = APIRouter()

    class SampleReq(BaseModel):
        name: str = Field(..., min_length=1)
        age: int = Field(..., gt=0)

        @field_validator("name")
        @classmethod
        def _no_spaces(cls, v: str) -> str:
            if " " in v:
                raise ValueError("name must not contain spaces")
            return v

    @router.post("/test-val-model")
    async def _val_model(data: SampleReq = Body(...)):
        return {"ok": True}

    @router.post("/test-val-type")
    async def _val_type(count: int = Body(..., embed=True)):
        return {"ok": True}

    @router.post("/test-val-struct")
    async def _val_struct(email: str = Body(...), age: int = Body(...)):
        return {"ok": True}

    with temp_routes(*router.routes), caplog.at_level(logging.WARNING):
        r1 = await client.post("/test-val-model", headers=headers, json={"name": "", "age": -1})
        r2 = await client.post("/test-val-type", headers=headers, json={"count": "not_a_number"})
        r3 = await client.post("/test-val-struct", headers=headers, json={})

    for resp in (r1, r2, r3):
        assert resp.status_code == 422
        data = resp.json()
        assert data["detail"] == ErrorCode.VALIDATION_ERROR
        assert data["error_code"] == ErrorCode.VALIDATION_ERROR
        assert isinstance(data["errors"], list) and len(data["errors"]) > 0
        assert all({"loc", "type", "msg"} <= set(e) for e in data["errors"])

    assert {"name", "age"} <= {e["loc"][-1] for e in r1.json()["errors"]}
    assert any("Request validation failed" in r.message for r in caplog.records)
    assert any("int" in str(e.get("type", "")).lower() for e in r2.json()["errors"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "exc_factory", "expected_type", "expected_substr"),
    [
        ("/test-gen-val", lambda: ValueError("Something went terribly wrong!"), "ValueError", "Something went terribly wrong"),
        ("/test-gen-key", lambda: KeyError("nonexistent_key"), "KeyError", "nonexistent_key"),
    ],
)
async def test_general_exception_handler_logging(client: AsyncClient, db_session, caplog, path, exc_factory, expected_type, expected_substr):
    _, headers = make_authed_user(db_session)
    router = APIRouter()

    @router.get(path)
    async def _boom():
        raise exc_factory()

    with temp_routes(*router.routes), caplog.at_level(logging.ERROR):
        resp = await client.get(path, headers=headers)

    assert resp.status_code == 500
    request_id = resp.headers.get("x-request-id")
    assert request_id
    assert resp.json() == {
        "detail": "ERR_INTERNAL_SERVER_ERROR",
        "error_code": "ERR_INTERNAL_SERVER_ERROR",
        "request_id": request_id,
    }
    assert any(
        "Exception occurred" in r.message
        and r.custom_fields.get("error_type") == expected_type
        and expected_substr in r.custom_fields.get("error", "")
        and r.custom_fields.get("request_id") == request_id
        and r.exc_info is not None
        for r in caplog.records
    )
