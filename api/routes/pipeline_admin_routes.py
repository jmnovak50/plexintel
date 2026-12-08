from __future__ import annotations

import threading
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from api.routes.admin_routes import require_admin
from api.services.pipeline_service import (
    get_pipeline_run,
    get_pipeline_runs,
    purge_pipeline_runs,
    request_pipeline_cancel,
    run_pipeline,
    try_acquire_pipeline_lock,
)

router = APIRouter()


@router.get("/admin/pipeline/runs/{run_id}/stages/{stage_key}/logs")
def admin_pipeline_stage_logs(
    run_id: int,
    stage_key: str,
    stdout_offset: int = Query(0, ge=0),
    stderr_offset: int = Query(0, ge=0),
    limit: int = Query(131072, ge=1, le=131072),
    view: Literal['operator','recorded'] = 'operator',
    exact: bool = False,
    admin_user=Depends(require_admin),
):
    from api.services.pipeline_logs import get_stage_logs
    run = get_pipeline_run(run_id)
    if run is None:raise HTTPException(status_code=404, detail="Run not found")
    try:
        payload = get_stage_logs(run, stage_key, stdout_offset=stdout_offset,
                                 stderr_offset=stderr_offset, limit=limit, view=view, exact=exact)
    except KeyError:
        raise HTTPException(status_code=404, detail="Stage not found") from None
    except OSError:
        raise HTTPException(status_code=503, detail="Stage output is temporarily unavailable") from None
    return JSONResponse(payload, headers={"Cache-Control": "no-store"})


def _serialize_run(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in ("started_at", "completed_at", "cancel_requested_at", "last_heartbeat_at"):
        v = out.get(key)
        if v is not None and hasattr(v, "isoformat"):
            out[key] = v.isoformat()
    stages = out.get("stages")
    if isinstance(stages, list):
        out["stages"] = [_serialize_stage(s) for s in stages]
    details = out.get("stage_details")
    if isinstance(details, list):
        out["stage_details"] = [_serialize_stage(s) for s in details]
    return out


def _serialize_stage(row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    for key in ("started_at", "completed_at"):
        v = out.get(key)
        if v is not None and hasattr(v, "isoformat"):
            out[key] = v.isoformat()
    return out


@router.get("/admin/pipeline/runs")
def admin_list_pipeline_runs(
    limit: int = Query(50, ge=1, le=200),
    admin_user=Depends(require_admin),
):
    payload = get_pipeline_runs(limit=limit)
    runs = [_serialize_run(r) for r in payload.get("runs", [])]
    return {"requested_by": admin_user["username"], "runs": runs}


@router.delete("/admin/pipeline/runs")
def admin_purge_pipeline_runs(
    keep: int = Query(50, ge=1, le=1000),
    admin_user=Depends(require_admin),
):
    result = purge_pipeline_runs(keep=keep)
    deleted_count = result["deleted_count"]
    detail = (
        f"Purged {deleted_count} older pipeline run{'s' if deleted_count != 1 else ''}."
        if deleted_count
        else "No eligible pipeline runs were old enough to purge."
    )
    return {
        "status": "ok",
        "requested_by": admin_user["username"],
        "keep": result["keep"],
        "deleted_count": deleted_count,
        "detail": detail,
    }


@router.get("/admin/pipeline/runs/{run_id}")
def admin_get_pipeline_run(run_id: int, admin_user=Depends(require_admin)):
    row = get_pipeline_run(run_id)
    if not row:
        raise HTTPException(status_code=404, detail="Run not found")
    return {"requested_by": admin_user["username"], "run": _serialize_run(row)}


@router.post("/admin/pipeline/runs/{run_id}/cancel", status_code=202)
def admin_cancel_pipeline_run(run_id: int, admin_user=Depends(require_admin)):
    result = request_pipeline_cancel(
        run_id=run_id,
        requested_by=admin_user["username"],
    )
    if result["status"] == "not_found":
        raise HTTPException(status_code=404, detail="Run not found")
    if result["status"] == "independent_workflow":
        raise HTTPException(status_code=409, detail="Discovery jobs cannot be cancelled through the ML pipeline endpoint.")
    if result["status"] == "already_terminal":
        raise HTTPException(
            status_code=409,
            detail=f"Run is already {result.get('run_status', 'terminal')}",
        )
    return {
        "status": "cancel_requested",
        "requested_by": admin_user["username"],
        "run_id": run_id,
        "detail": "Pipeline cancellation requested. The active stage will stop shortly.",
    }


@router.post("/admin/pipeline/trigger")
def admin_trigger_pipeline(admin_user=Depends(require_admin)):
    username = admin_user["username"]
    pipeline_lock = try_acquire_pipeline_lock(source="web")
    if pipeline_lock is None:
        raise HTTPException(
            status_code=409,
            detail="Pipeline already running; refusing duplicate execution.",
        )

    def worker() -> None:
        try:
            run_pipeline(
                delivery_type="manual",
                triggered_by=username,
                schedule_key=None,
                invocation_source="web",
                acquired_lock=pipeline_lock,
            )
        except Exception as exc:
            print(f"Manual pipeline error: {exc}")
        finally:
            pipeline_lock.release()

    thread = threading.Thread(target=worker, daemon=True)
    try:
        thread.start()
    except Exception:
        pipeline_lock.release()
        raise
    return {
        "status": "accepted",
        "requested_by": username,
        "detail": "Pipeline started in the background. Refresh runs to see progress.",
    }
