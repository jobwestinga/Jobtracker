"""Ordered operation batches and the accepted operation inventory."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from .. import feed, ops
from ..dependencies import require_device
from ..runtime import _lock, svc

router = APIRouter()


class OpRequest(BaseModel):
    op_id: str = Field(min_length=8, max_length=64)
    op: str = Field(min_length=1, max_length=64)
    params: dict = Field(default_factory=dict)
    device_id: Optional[str] = None

class OpBatch(BaseModel):
    ops: list[OpRequest] = Field(min_length=1, max_length=200)

# A full backup restore, the largest real batch, is about 1.2 MB.
MAX_OPS_BYTES = 8 * 1024 * 1024


async def _read_batch(request: Request) -> OpBatch:
    """Read and check the body only once the token is known to be good.

    Declaring the batch as a body parameter made FastAPI read and parse all of
    it before the token check, so anyone who could reach the server could make
    it hold hundreds of megabytes just to answer 401.
    """
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > MAX_OPS_BYTES):
        raise HTTPException(status_code=413, detail="request body too large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_OPS_BYTES:
            raise HTTPException(status_code=413, detail="request body too large")
    try:
        return OpBatch.model_validate_json(bytes(body))
    except ValidationError as exc:
        # The same 422 shape FastAPI gave when it parsed the body itself.
        raise RequestValidationError(
            [{**error, "loc": ("body", *error["loc"])} for error in exc.errors(include_url=False)]
        ) from None


@router.post("/ops")
async def apply_ops(request: Request, device: str = Depends(require_device)) -> dict:
    batch = await _read_batch(request)
    return await run_in_threadpool(_apply_batch, batch, device)


def _apply_batch(batch: OpBatch, device: str) -> dict:
    """Apply operations in the order given.

    A failure stops the batch: the client's outbox is ordered, and letting later
    operations jump a failed one is how a queue silently corrupts state. The
    response says exactly how far it got.
    """
    results: list[dict] = []
    with _lock:
        service = svc()
        for index, item in enumerate(batch.ops):
            try:
                result = ops.apply_op(
                    service, item.op, item.params, item.op_id, item.device_id or device,
                    request_device=device,
                )
            except ops.OpError as exc:
                return JSONResponse(
                    status_code=exc.status,
                    content={
                        "detail": exc.message,
                        "failed_op_id": item.op_id,
                        "failed_index": index,
                        "applied": results,
                        "seq": feed.current_seq(service.db.connection),
                    },
                )
            results.append({"op_id": item.op_id, "result": result})
        return {"applied": results, "seq": feed.current_seq(service.db.connection)}

@router.get("/ops/known")
def known_ops(device: str = Depends(require_device)) -> dict:
    return {"ops": ops.known_ops()}
