import json
import re
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.material import Material, MaterialFormat, ParseStatus
from app.parsers.markdown_parser import parse_markdown
from app.repositories.project_material_repository import (
    list_ready_materials_for_project,
)


def _ready_required_error() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "MATERIAL_READY_REQUIRED",
            "message": "at least one ready material is required",
        },
    )


@dataclass(frozen=True)
class MaterialSnapshot:
    material_id: int
    content_hash: str
    text: str
    blocks: list[dict[str, Any]]


def read_material_snapshot(
    material: Material, *, storage_dir: Path
) -> MaterialSnapshot | None:
    """Only call after the repository has checked ownership and project binding."""
    metadata = material.source_metadata
    location = material.parsed_content_location
    if (
        material.parse_status != ParseStatus.READY.value
        or material.deletion_started_at is not None
        or material.normalized_format != MaterialFormat.MARKDOWN.value
        or not isinstance(metadata, dict)
        or not location
        or not re.fullmatch(rf"parsed/{material.id}/(content|[0-9]+)\.md", location)
    ):
        return None
    sources = Path(location).with_suffix(".sources.json")
    if metadata.get("sources_path") != sources.as_posix():
        return None

    try:
        root = storage_dir.resolve()
        body = (root / location).resolve()
        mapping = (root / sources).resolve()
        if not body.is_relative_to(root) or not mapping.is_relative_to(root):
            return None
        raw = body.read_bytes()
        if sha256(raw).hexdigest() != material.content_hash:
            return None
        encoded = mapping.read_bytes()
        if (
            "sources_hash" in metadata
            and sha256(encoded).hexdigest() != metadata["sources_hash"]
        ):
            return None
        data = json.loads(encoded.decode("utf-8"))
        if (
            not isinstance(data, dict)
            or type(data.get("material_id")) is not int
            or data.get("material_id") != material.id
            or data.get("normalized_format") != material.normalized_format
        ):
            return None
        blocks = data.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            return None

        if "sources_hash" in metadata:
            if data.get("content_hash") != material.content_hash:
                return None
            text = raw.decode("utf-8")
        else:
            # 旧 READY 产物没有两个摘要。核对全部块，只在内存中纠正旧章节路径。
            if "content_hash" in data:
                return None
            document = parse_markdown(raw)
            if len(blocks) != len(document.blocks):
                return None
            for old, current in zip(blocks, document.blocks, strict=True):
                if not isinstance(old, dict) or not isinstance(old.get("source"), dict):
                    return None
                old["source"]["section_path"] = current["source"]["section_path"]
                if old != current:
                    return None
            text, blocks = document.text, document.blocks
    except (OSError, ValueError, RecursionError):
        return None

    if not text.strip():
        return None
    return MaterialSnapshot(material.id, material.content_hash, text, blocks)


def require_ready_materials_or_raise(
    db: Session,
    *,
    project_id: int,
    user_id: int,
    storage_dir: Path,
) -> list[Material]:
    ready_materials = list_ready_materials_for_project(
        db,
        project_id=project_id,
        user_id=user_id,
    )
    usable_materials = [
        material
        for material in ready_materials
        if read_material_snapshot(material, storage_dir=storage_dir) is not None
    ]
    if not usable_materials:
        raise _ready_required_error()
    return usable_materials
