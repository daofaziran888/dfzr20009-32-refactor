"""师承受理接口：预看、找回原受理、确认回执、退办和按原受理重试。

受理凭据按原号公开：谱系脉络与授徒记录各自的工作台都可以用同一套接口找回，
但确认时会核对凭据来源工作台，避免张冠李戴。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services import acceptance, mentorship

router = APIRouter(prefix="/api/mentorship", tags=["师承判定"])

ALLOWED_WORKBENCHES = (mentorship.WORKBENCH_LINEAGE, mentorship.WORKBENCH_APPRENTICE)


class PreviewPayload(BaseModel):
    workbench: str
    values: dict[str, Any] = Field(default_factory=dict)


class ConfirmPayload(BaseModel):
    acceptance_no: str
    workbench: str | None = None


class VerifyPayload(BaseModel):
    lineage_acceptance_no: str
    apprentice_acceptance_no: str


class ReturnPayload(BaseModel):
    acceptance_no: str
    basis: str | None = None
    action: str | None = None
    allow_confirmed: bool = False


class RetryPayload(BaseModel):
    acceptance_no: str
    lineage_id: int | None = None
    workbench: str | None = None


class AcceptPreviewPayload(BaseModel):
    workbench: str
    entry_id: int
    values: dict[str, Any] = Field(default_factory=dict)
    action: str | None = None


class HandoffPayload(BaseModel):
    acceptance_no: str
    branch_id: int | None = None
    workbench: str | None = None


def _workbench(value: str) -> str:
    if value not in ALLOWED_WORKBENCHES:
        raise HTTPException(status_code=400, detail=f"未知工作台：{value}")
    return value


@router.post("/preview")
def preview(payload: PreviewPayload) -> dict[str, Any]:
    """预看：按待提交值先算师承判定和快照指纹，不落业务记录。"""
    return acceptance.precheck(_workbench(payload.workbench), payload.values)


@router.post("/accept")
def accept_preview(payload: AcceptPreviewPayload) -> dict[str, Any]:
    """按预看受理发号：同一工作台、同一记录、同一动作只发一次号。"""
    return acceptance.accept_preview(
        {
            "workbench": _workbench(payload.workbench),
            "entry_id": payload.entry_id,
            "values": payload.values,
            "action": payload.action,
        }
    )


@router.get("/acceptances/{no}")
def get_acceptance(no: str) -> dict[str, Any]:
    """按原受理编号找回凭据，供各工作台核对来源与当前状态。"""
    record = acceptance.find(no)
    if record is None:
        raise HTTPException(status_code=404, detail=f"受理编号 {no} 不存在")
    workbench = record.get("工作台")
    return {
        "ok": True,
        "workbench": workbench,
        "workbench_name": "谱系脉络" if workbench == "lineage" else "授徒记录",
        "acceptance": record,
    }


@router.post("/acceptances/confirm")
def confirm_acceptance(payload: ConfirmPayload) -> dict[str, Any]:
    workbench = _workbench(payload.workbench) if payload.workbench else None
    record, message = acceptance.confirm(payload.acceptance_no, workbench=workbench)
    return {
        "ok": record is not None and record.get("状态") == acceptance.STATUS_CONFIRMED,
        "message": message,
        "acceptance": record,
    }


@router.post("/acceptances/return")
def return_acceptance(payload: ReturnPayload) -> dict[str, Any]:
    record, message = acceptance.return_pending(
        payload.acceptance_no, basis=payload.basis, action=payload.action,
        allow_confirmed=payload.allow_confirmed,
    )
    return {
        "ok": record is not None,
        "message": message,
        "acceptance": record,
    }


@router.post("/acceptances/retry")
def retry_acceptance(payload: RetryPayload) -> dict[str, Any]:
    workbench = _workbench(payload.workbench) if payload.workbench else None
    record, message = acceptance.retry(
        payload.acceptance_no, lineage_id=payload.lineage_id, workbench=workbench,
    )
    return {
        "ok": record is not None,
        "message": message,
        "acceptance": record,
    }


@router.post("/acceptances/verify")
def verify_acceptances(payload: VerifyPayload) -> dict[str, Any]:
    """核对两张受理凭据分别来自哪个工作台，并确认它们指向同一师承关系。"""
    return acceptance.verify_credentials(
        payload.lineage_acceptance_no, payload.apprentice_acceptance_no,
    )


@router.post("/acceptances/handoff")
def handoff_acceptance(payload: HandoffPayload) -> dict[str, Any]:
    """把受理凭据交接到实际承接分脉，原号不变。"""
    workbench = _workbench(payload.workbench) if payload.workbench else None
    record, message = acceptance.handoff(
        payload.acceptance_no, branch_id=payload.branch_id, workbench=workbench,
    )
    return {
        "ok": record is not None,
        "message": message,
        "acceptance": record,
    }
