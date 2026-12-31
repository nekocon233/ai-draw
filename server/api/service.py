"""
服务状态管理 API
"""
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from server.ai_draw_service import AIDrawService, get_ai_draw_service
from server.auth import can_use_agy_image, get_current_user, get_current_user_optional
from server.models import User
from server.schemas import ServiceStatusResponse
from server.generation.tasks import TaskBusyError
from server.lora_catalog import workflow_lora_options
from utils.agy_image_protocol import WORKFLOW as AGY_IMAGE_WORKFLOW

router = APIRouter(prefix="/service", tags=["服务管理"])


@router.get("/pose-embedding-check", dependencies=[Depends(get_current_user)])
async def check_pose_embedding() -> JSONResponse:
    """The browser checks whether an enabled extension removed these headers."""
    return JSONResponse(
        {"probe": "pose-embedding-v1"},
        headers={
            "Content-Security-Policy": "frame-ancestors 'none'",
            "X-Frame-Options": "DENY",
            "Cache-Control": "no-store",
        },
    )


@router.get("/status", response_model=ServiceStatusResponse)
async def get_service_status(service: AIDrawService = Depends(get_ai_draw_service)) -> ServiceStatusResponse:
    """获取服务状态"""
    return ServiceStatusResponse(
        available=service.is_service_available,
        message="服务正常" if service.is_service_available else "服务不可用"
    )


class ToggleNodeRequest(BaseModel):
    enabled: bool
    free_vram: bool = False


@router.get("/nodes")
async def get_comfyui_nodes(
    refresh: bool = Query(default=False),
    service: AIDrawService = Depends(get_ai_draw_service),
    _: User = Depends(get_current_user),
) -> dict:
    """获取所有 ComfyUI GPU 节点的实时状态、显存与避让原因。"""
    return await service.get_comfyui_nodes(refresh=refresh)


@router.post("/nodes/{node_id}/toggle")
async def toggle_comfyui_node(
    node_id: str,
    body: ToggleNodeRequest,
    service: AIDrawService = Depends(get_ai_draw_service),
    _: User = Depends(get_current_user),
) -> dict:
    """启用或暂停指定远端 GPU 节点（如 RTX 4090）。"""
    try:
        result = await service.toggle_comfyui_node(node_id, body.enabled, free_vram=body.free_vram)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"success": True, **result}


@router.post("/nodes/{node_id}/free")
async def free_comfyui_node_vram(
    node_id: str,
    service: AIDrawService = Depends(get_ai_draw_service),
    _: User = Depends(get_current_user),
) -> dict:
    """手动释放指定节点上 ComfyUI 缓存的显存。"""
    try:
        result = await service.free_comfyui_node_vram(node_id)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return {"success": True, **result}


@router.post("/start", dependencies=[Depends(get_current_user)])
async def start_service(service: AIDrawService = Depends(get_ai_draw_service)) -> dict:
    """启动服务"""
    await service.start_service()
    return {"success": True, "message": "服务已启动"}


@router.post("/stop", dependencies=[Depends(get_current_user)])
async def stop_service(service: AIDrawService = Depends(get_ai_draw_service)) -> dict:
    """停止服务"""
    if service.generation.tasks.active is not None:
        raise HTTPException(status_code=409, detail="已有生成任务正在运行，无法停止服务")
    service.stop_service()
    return {"success": True, "message": "服务已停止"}


@router.get("/workflows")
async def get_available_workflows(
    response: Response,
    service: AIDrawService = Depends(get_ai_draw_service),
    current_user: User | None = Depends(get_current_user_optional),
) -> dict:
    """获取可用的工作流列表和默认工作流"""
    from utils.config_loader import get_config

    response.headers["Cache-Control"] = "private, no-store"
    workflows = service.catalog.list()
    if not can_use_agy_image(current_user.id if current_user else None):
        workflows = [item for item in workflows if item["key"] != AGY_IMAGE_WORKFLOW]
    return {
        "workflows": workflows,
        "default_workflow": get_config().workflow_defaults.current_workflow_type,
    }


@router.get("/loras")
async def get_workflow_loras(
    workflow: str,
    service: AIDrawService = Depends(get_ai_draw_service),
    current_user: User = Depends(get_current_user),
) -> dict:
    if workflow == AGY_IMAGE_WORKFLOW and not can_use_agy_image(current_user.id):
        raise HTTPException(status_code=404, detail=f"未知工作流: {workflow}")
    try:
        metadata = service.catalog.metadata(workflow)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    if not metadata.get("lora_models"):
        return {"workflow": workflow, "models": []}
    try:
        node = await service.get_comfyui_object_info("LoraLoaderModelOnly")
        models = workflow_lora_options(metadata, node)
    except Exception as error:
        raise HTTPException(status_code=503, detail="暂时无法获取 LoRA 列表，请检查 ComfyUI 后重试") from error
    return {"workflow": workflow, "models": models}


@router.get("/workflow/defaults")
async def get_workflow_defaults(
    response: Response,
    current_user: User | None = Depends(get_current_user_optional),
) -> dict:
    """获取工作流默认配置"""
    from utils.config_loader import get_config
    response.headers["Cache-Control"] = "private, no-store"
    defaults = get_config().workflow_defaults.model_dump()
    if not can_use_agy_image(current_user.id if current_user else None):
        defaults["workflow_metadata"].pop(AGY_IMAGE_WORKFLOW, None)
    return {"success": True, "defaults": defaults}


@router.post("/workflow/switch", dependencies=[Depends(get_current_user)])
async def switch_workflow(
    workflow_type: str,
    service: AIDrawService = Depends(get_ai_draw_service)
) -> dict:
    """切换工作流"""
    if workflow_type == AGY_IMAGE_WORKFLOW:
        raise HTTPException(status_code=422, detail=f"未知服务工作流: {workflow_type}")
    try:
        service.switch_workflow(workflow_type)
    except TaskBusyError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return {"success": True, "workflow": workflow_type}
