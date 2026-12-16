"""把工程、目标和候选整理成接口和推送里的样子。接口与排队用同一份，前端只认这一种格式。"""
from __future__ import annotations

from collections import Counter
from typing import Iterable, Optional

from sqlalchemy.orm import Session

from server.models import StyleCandidate, StyleProject, StyleTarget
from server.style import imaging, store
from server.style.prompt import MAX_PAIRS

STATUSES = ("queued", "running", "done", "failed")


# ------------------------------------------------------------------ 参考组
def find_group(groups: Optional[list], group_id: Optional[str]) -> Optional[dict]:
    return next((group for group in groups or [] if group.get("id") == group_id), None)


def usable_examples(group: Optional[dict]) -> list[dict]:
    """这一组里启用的样例，按排好的顺序取前 MAX_PAIRS 对。"""
    return [example for example in (group or {}).get("examples", []) if example.get("enabled")][:MAX_PAIRS]


def group_scale(project: StyleProject, group: Optional[dict]) -> float:
    widths = [example.get("line_width") for example in usable_examples(group)]
    return imaging.group_scale(widths, (project.settings or {}).get("scale"))


def project_scales(project: StyleProject) -> dict:
    return {group["id"]: group_scale(project, group) for group in project.groups or []}


def group_view(project: StyleProject, group: dict) -> dict:
    return {**group, "scale": group_scale(project, group), "usable": len(usable_examples(group))}


# ------------------------------------------------------------------ 目标和候选
def candidate_view(candidate: StyleCandidate) -> dict:
    return {
        "candidate_id": candidate.candidate_id,
        "status": candidate.status,
        "file": candidate.file,
        "thumbnail": candidate.thumbnail,
        "metrics": candidate.metrics,
        "flags": candidate.flags or [],
        "request": candidate.request or {},
        "error": candidate.error,
        "retry_at": candidate.retry_at.isoformat() if candidate.retry_at else None,
        "created_at": candidate.created_at.isoformat() if candidate.created_at else None,
        "finished_at": candidate.finished_at.isoformat() if candidate.finished_at else None,
    }


def auto_pick(candidates: Iterable[StyleCandidate]) -> Optional[str]:
    done = [item for item in candidates if item.status == "done" and item.metrics]
    if not done:
        return None
    return min(done, key=lambda item: (imaging.rank(item.metrics, item.flags or []), item.id)).candidate_id


def target_view(target: StyleTarget, candidates: list[StyleCandidate], scales: dict) -> dict:
    ordered = sorted(candidates, key=lambda item: item.id)
    picked = target.picked_id if any(item.candidate_id == target.picked_id and item.status == "done" for item in ordered) else None
    base = scales.get(target.group_id)
    return {
        "target_id": target.target_id,
        "name": target.name,
        "file": target.source_file,
        "thumbnail": target.thumbnail,
        "lines": target.lines_file,
        "width": target.width,
        "height": target.height,
        "has_alpha": target.has_alpha,
        "group_id": target.group_id,
        "picked_id": picked,
        "auto_id": auto_pick(ordered),
        "manual": target.manual_file,
        "position": target.position,
        "scale": imaging.fit_scale((target.width, target.height), base) if base else None,
        "candidates": [candidate_view(item) for item in ordered],
    }


def counts(db: Session, project_id: str) -> dict:
    rows = db.query(StyleCandidate.status, StyleCandidate.target_id).filter(StyleCandidate.project_id == project_id).all()
    tally = Counter(status for status, _ in rows)
    result = {status: tally.get(status, 0) for status in STATUSES}
    result["targets"] = db.query(StyleTarget.id).filter(StyleTarget.project_id == project_id).count()
    result["converted"] = len({target for status, target in rows if status == "done"})
    return result


def project_summary(db: Session, project: StyleProject) -> dict:
    first = db.query(StyleTarget.thumbnail).filter(StyleTarget.project_id == project.project_id).order_by(StyleTarget.position, StyleTarget.id).first()
    return {
        "project_id": project.project_id,
        "name": project.name,
        "base_url": store.project_url(project.user_id, project.project_id),
        "thumbnail": first[0] if first else None,
        "groups": len(project.groups or []),
        "counts": counts(db, project.project_id),
        "updated_at": project.updated_at.isoformat() if project.updated_at else None,
    }


def project_detail(db: Session, project: StyleProject, queue: dict) -> dict:
    targets = db.query(StyleTarget).filter(StyleTarget.project_id == project.project_id).order_by(StyleTarget.position, StyleTarget.id).all()
    by_target: dict[str, list[StyleCandidate]] = {}
    for candidate in db.query(StyleCandidate).filter(StyleCandidate.project_id == project.project_id).order_by(StyleCandidate.id).all():
        by_target.setdefault(candidate.target_id, []).append(candidate)
    scales = project_scales(project)
    return {
        "project_id": project.project_id,
        "name": project.name,
        "revision": project.revision,
        "base_url": store.project_url(project.user_id, project.project_id),
        "settings": {"count": 2, "scale": None, **(project.settings or {})},
        "groups": [group_view(project, group) for group in project.groups or []],
        "targets": [target_view(target, by_target.get(target.target_id, []), scales) for target in targets],
        "counts": counts(db, project.project_id),
        "queue": queue,
        "updated_at": project.updated_at.isoformat() if project.updated_at else None,
    }


def target_payload(db: Session, project: StyleProject, target_id: str) -> Optional[dict]:
    target = db.query(StyleTarget).filter(StyleTarget.target_id == target_id, StyleTarget.project_id == project.project_id).first()
    if target is None:
        return None
    candidates = db.query(StyleCandidate).filter(StyleCandidate.target_id == target_id).all()
    return target_view(target, candidates, project_scales(project))


def event(db: Session, user_id: int, project_id: str, target_ids: Iterable[str], queue: dict) -> Optional[dict]:
    """推送给工程所有者的概要：各状态计数，以及刚变化的目标。"""
    project = db.query(StyleProject).filter(StyleProject.project_id == project_id, StyleProject.user_id == user_id).first()
    if project is None:
        return None
    targets = [view for view in (target_payload(db, project, target_id) for target_id in dict.fromkeys(target_ids)) if view]
    return {"project_id": project_id, "name": project.name, "revision": project.revision, "counts": counts(db, project_id),
            "queue": queue, "targets": targets}
