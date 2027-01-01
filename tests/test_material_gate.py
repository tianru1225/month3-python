import json
from hashlib import sha256

import pytest
from fastapi import HTTPException

from app.models.learning_project import LearningProject
from app.models.material import Material, MaterialFormat
from app.models.material import ParseStatus
from app.models.project_material import ProjectMaterialBinding
from app.models.user import User
from app.parsers.markdown_parser import parse_markdown
from app.services.material_gate import read_material_snapshot, require_ready_materials_or_raise

CONTENT = b"# Ready\n\n### A\n\n### B\n\ncontent\n"


def _create_user(db_session, username: str) -> User:
    user = User(username=username, password_hash="test-password-hash")
    db_session.add(user)
    db_session.flush()
    return user


def _create_project(db_session, user_id: int, name: str) -> LearningProject:
    project = LearningProject(
        user_id=user_id,
        name=name,
    )
    db_session.add(project)
    db_session.flush()
    return project


def _create_ready_version(
    db_session,
    user_id: int,
    *,
    parse_status: str = ParseStatus.READY.value,
) -> Material:

    version = Material(
        user_id=user_id, name="门禁测试资料",
        original_filename="guide.md",
        normalized_format=MaterialFormat.MARKDOWN.value,
        mime_type="text/markdown",
        size_bytes=len(CONTENT),
        content_hash=sha256(CONTENT).hexdigest(),
        storage_object_key=f"{user_id}/source.md",
        parse_status=parse_status,
    )
    db_session.add(version)
    db_session.flush()
    version.parsed_content_location = f"parsed/{version.id}/{version.id}.md"
    version.source_metadata = {
        "sources_path": f"parsed/{version.id}/{version.id}.sources.json"
    }
    return version


def _bind(db_session, project_id: int, material_id: int) -> None:
    db_session.add(
        ProjectMaterialBinding(
            project_id=project_id,
            material_id=material_id,
        )
    )


def _write_ready_output(storage_dir, version: Material) -> None:
    parsed_path = storage_dir / version.parsed_content_location
    parsed_path.parent.mkdir(parents=True, exist_ok=True)
    parsed_path.write_bytes(CONTENT)
    parsed_path.with_suffix(".sources.json").write_text(
        json.dumps(
            {
                "material_id": version.id,
                "normalized_format": MaterialFormat.MARKDOWN.value,
                "blocks": parse_markdown(CONTENT).blocks,
            }
        ),
        encoding="utf-8",
    )


def _assert_ready_required(db_session, project_id: int, user_id: int, tmp_path) -> None:
    with pytest.raises(HTTPException) as exc_info:
        require_ready_materials_or_raise(
            db_session,
            project_id=project_id,
            user_id=user_id,
            storage_dir=tmp_path,
        )

    assert exc_info.value.status_code == 409
    assert exc_info.value.detail["code"] == "MATERIAL_READY_REQUIRED"


def test_gate_returns_only_current_project_active_ready_material(
    db_session,
    tmp_path,
) -> None:
    user = _create_user(db_session, "gate-project-scope")
    first_project = _create_project(db_session, user.id, "第一个项目")
    second_project = _create_project(db_session, user.id, "第二个项目")
    first_version = _create_ready_version(db_session, user.id)
    second_version = _create_ready_version(db_session, user.id)
    _bind(db_session, first_project.id, first_version.id)
    _bind(db_session, second_project.id, second_version.id)
    db_session.commit()
    _write_ready_output(tmp_path, first_version)
    _write_ready_output(tmp_path, second_version)

    result = require_ready_materials_or_raise(
        db_session,
        project_id=first_project.id,
        user_id=user.id,
        storage_dir=tmp_path,
    )

    assert [version.id for version in result] == [first_version.id]


def test_unbound_ready_material_no_longer_passes_gate(db_session, tmp_path) -> None:
    user = _create_user(db_session, "gate-unbound")
    project = _create_project(db_session, user.id, "解绑门禁项目")
    version = _create_ready_version(db_session, user.id)
    binding = ProjectMaterialBinding(
        project_id=project.id,
        material_id=version.id,
    )
    db_session.add(binding)
    db_session.commit()
    _write_ready_output(tmp_path, version)

    binding.unbound_at = version.uploaded_at
    db_session.commit()
    _assert_ready_required(db_session, project.id, user.id, tmp_path)


@pytest.mark.parametrize(
    "parse_status",
    [
        ParseStatus.UPLOADED.value,
        ParseStatus.QUEUED.value,
        ParseStatus.PARSING.value,
        ParseStatus.FAILED.value,
    ],
)
def test_non_ready_status_is_rejected(
    db_session,
    tmp_path,
    parse_status: str,
) -> None:
    user = _create_user(db_session, f"gate-{parse_status.lower()}")
    project = _create_project(db_session, user.id, "状态门禁项目")
    version = _create_ready_version(
        db_session,
        user.id,
        parse_status=parse_status,
    )
    _bind(db_session, project.id, version.id)
    db_session.commit()
    _assert_ready_required(db_session, project.id, user.id, tmp_path)


@pytest.mark.parametrize(
    "output_kind",
    [
        "missing",
        "missing_source",
        "empty",
        "bad_source",
        "wrong_version",
        "wrong_format",
        "empty_blocks",
        "wrong_offset",
    ],
)
def test_invalid_ready_output_is_rejected(
    db_session,
    tmp_path,
    output_kind: str,
) -> None:
    user = _create_user(db_session, f"gate-output-{output_kind}")
    project = _create_project(db_session, user.id, "产物门禁项目")
    version = _create_ready_version(db_session, user.id)
    _bind(db_session, project.id, version.id)
    db_session.commit()

    parsed_path = tmp_path / version.parsed_content_location
    _write_ready_output(tmp_path, version)
    sources = parsed_path.with_suffix(".sources.json")
    source_map = json.loads(sources.read_bytes())
    if output_kind == "missing":
        parsed_path.unlink()
    elif output_kind == "missing_source":
        sources.unlink()
    elif output_kind == "empty":
        parsed_path.write_bytes(b"  \n")
    elif output_kind == "bad_source":
        sources.write_bytes(b"{not-json}")
    elif output_kind == "wrong_version":
        source_map["material_id"] = version.id + 1
    elif output_kind == "wrong_format":
        source_map["normalized_format"] = "txt"
    elif output_kind == "empty_blocks":
        source_map["blocks"] = []
    elif output_kind == "wrong_offset":
        source_map["blocks"][0]["char_end"] += 1
    if output_kind in {"wrong_version", "wrong_format", "empty_blocks", "wrong_offset"}:
        sources.write_text(json.dumps(source_map), encoding="utf-8")

    _assert_ready_required(db_session, project.id, user.id, tmp_path)


def test_legacy_snapshot_corrects_skipped_levels_without_rewriting(db_session, tmp_path):
    user = _create_user(db_session, "gate-legacy")
    material = _create_ready_version(db_session, user.id)
    _write_ready_output(tmp_path, material)
    path = tmp_path / material.source_metadata["sources_path"]
    legacy = json.loads(path.read_bytes())
    for block in legacy["blocks"][-2:]:
        block["source"]["section_path"] = ["Ready", "A", "B"]
    original = json.dumps(legacy).encode()
    path.write_bytes(original)

    snapshot = read_material_snapshot(material, storage_dir=tmp_path)
    assert snapshot is not None
    assert snapshot.content_hash == sha256(CONTENT).hexdigest()
    assert snapshot.blocks[-1]["source"]["section_path"] == ["Ready", "B"]
    assert path.read_bytes() == original
    assert "sources_hash" not in material.source_metadata


def test_gate_enforces_project_and_material_owner(db_session, tmp_path) -> None:
    owner = _create_user(db_session, "gate-owner")
    other = _create_user(db_session, "gate-other")
    owner_project = _create_project(db_session, owner.id, "Owner 项目")
    other_project = _create_project(db_session, other.id, "Other 项目")
    owner_version = _create_ready_version(db_session, owner.id)
    other_version = _create_ready_version(db_session, other.id)
    _bind(db_session, owner_project.id, other_version.id)
    _bind(db_session, other_project.id, owner_version.id)
    db_session.commit()
    _write_ready_output(tmp_path, owner_version)
    _write_ready_output(tmp_path, other_version)

    _assert_ready_required(db_session, owner_project.id, owner.id, tmp_path)
    _assert_ready_required(db_session, other_project.id, other.id, tmp_path)


def test_multiple_ready_versions_are_sorted(db_session, tmp_path) -> None:
    user = _create_user(db_session, "gate-multiple")
    project = _create_project(db_session, user.id, "多资料项目")
    first = _create_ready_version(db_session, user.id)
    second = _create_ready_version(db_session, user.id)
    _bind(db_session, project.id, first.id)
    _bind(db_session, project.id, second.id)
    db_session.commit()
    _write_ready_output(tmp_path, first)
    _write_ready_output(tmp_path, second)

    result = require_ready_materials_or_raise(
        db_session,
        project_id=project.id,
        user_id=user.id,
        storage_dir=tmp_path,
    )

    assert [version.id for version in result] == sorted([first.id, second.id])
