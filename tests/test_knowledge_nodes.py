import json
from hashlib import sha256

import pytest
from sqlalchemy import select

from app.models.learning_project import LearningProject
from app.models.material import Material, ParseStatus
from app.models.project_material import ProjectMaterialBinding
from app.parsers.markdown_parser import parse_markdown
from app.services import knowledge_service


@pytest.fixture(autouse=True)
def isolated_material_storage(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        knowledge_service,
        "MATERIAL_STORAGE_DIR",
        tmp_path / "materials",
    )


def _register_and_login(client, username: str) -> dict[str, str]:
    password = "day132-knowledge-password"
    assert (
        client.post(
            "/users",
            json={"username": username, "password": password},
        ).status_code
        == 201
    )
    response = client.post(
        "/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _user_id(db_session, username: str) -> int:
    from app.models.user import User

    user = db_session.scalar(select(User).where(User.username == username))
    assert user is not None
    return user.id


def _project(db_session, user_id: int, name: str) -> LearningProject:
    project = LearningProject(
        user_id=user_id,
        name=name,
    )
    db_session.add(project)
    db_session.commit()
    db_session.refresh(project)
    return project


def _node(client, headers, project_id: int, title: str) -> dict:
    response = client.post(
        f"/projects/{project_id}/knowledge-nodes",
        headers=headers,
        json={
            "title": title,
            "description": f"{title} description",
            "difficulty": 3,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_create_list_get_and_owner_scope(client, db_session) -> None:
    headers = _register_and_login(client, "knowledge-owner")
    other = _register_and_login(client, "knowledge-other")
    project = _project(db_session, _user_id(db_session, "knowledge-owner"), "owner")
    node = _node(client, headers, project.id, "Markdown basics")

    listed = client.get(
        f"/projects/{project.id}/knowledge-nodes",
        headers=headers,
    )
    detail = client.get(
        f"/projects/{project.id}/knowledge-nodes/{node['id']}",
        headers=headers,
    )
    forbidden = client.get(
        f"/projects/{project.id}/knowledge-nodes",
        headers=other,
    )

    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()] == [node["id"]]
    assert detail.status_code == 200
    assert "status" not in detail.json()
    assert detail.json()["sources"] == []
    assert forbidden.status_code == 404
    assert forbidden.json()["detail"]["code"] == "PROJECT_NOT_FOUND"


@pytest.mark.parametrize(
    "payload",
    [
        {"title": " ", "description": "valid"},
        {"title": "valid", "description": " "},
        {"title": "valid", "description": "valid", "difficulty": 0},
        {"title": "valid", "description": "valid", "difficulty": 6},
    ],
)
def test_node_validation(client, db_session, payload) -> None:
    headers = _register_and_login(client, "knowledge-validation")
    project = _project(
        db_session,
        _user_id(db_session, "knowledge-validation"),
        "validation",
    )
    response = client.post(
        f"/projects/{project.id}/knowledge-nodes",
        headers=headers,
        json=payload,
    )
    assert response.status_code == 422


def test_prerequisite_idempotency_cycle_and_delete(client, db_session) -> None:
    headers = _register_and_login(client, "knowledge-graph")
    project = _project(db_session, _user_id(db_session, "knowledge-graph"), "graph")
    foundation = _node(client, headers, project.id, "Foundation")
    advanced = _node(client, headers, project.id, "Advanced")

    path = (
        f"/projects/{project.id}/knowledge-nodes/{advanced['id']}"
        f"/prerequisites/{foundation['id']}"
    )
    reverse = (
        f"/projects/{project.id}/knowledge-nodes/{foundation['id']}"
        f"/prerequisites/{advanced['id']}"
    )

    first = client.post(path, headers=headers)
    duplicate = client.post(path, headers=headers)
    cycle = client.post(reverse, headers=headers)
    deleted = client.delete(path, headers=headers)
    repeated_delete = client.delete(path, headers=headers)

    assert first.status_code == 201
    assert duplicate.status_code == 200
    assert duplicate.json()["id"] == first.json()["id"]
    assert cycle.status_code == 409
    assert cycle.json()["detail"]["code"] == "KNOWLEDGE_PREREQUISITE_CYCLE"
    assert deleted.status_code == 204
    assert repeated_delete.status_code == 204


def test_self_and_cross_project_edges_are_rejected(client, db_session) -> None:
    headers = _register_and_login(client, "knowledge-cross-project")
    user_id = _user_id(db_session, "knowledge-cross-project")
    project = _project(db_session, user_id, "one")
    other_project = _project(db_session, user_id, "two")
    node = _node(client, headers, project.id, "One")
    foreign = _node(client, headers, other_project.id, "Foreign")

    self_path = (
        f"/projects/{project.id}/knowledge-nodes/{node['id']}"
        f"/prerequisites/{node['id']}"
    )
    foreign_path = (
        f"/projects/{project.id}/knowledge-nodes/{node['id']}"
        f"/prerequisites/{foreign['id']}"
    )

    self_response = client.post(self_path, headers=headers)
    foreign_response = client.post(foreign_path, headers=headers)

    assert self_response.status_code == 400
    assert self_response.json()["detail"]["code"] == "KNOWLEDGE_PREREQUISITE_INVALID"
    assert foreign_response.status_code == 404
    assert foreign_response.json()["detail"]["code"] == "KNOWLEDGE_NODE_NOT_FOUND"


def _ready_source(db_session, project_id: int, user_id: int, tmp_path):
    raw = b"# Foundations\n\nMarkdown graph\n"
    version = Material(
        user_id=user_id, name="source",
        original_filename="guide.md",
        normalized_format="markdown",
        mime_type="text/markdown",
        size_bytes=len(raw),
        content_hash=sha256(raw).hexdigest(),
        storage_object_key=f"{user_id}/guide.md",
        parser_name="markdown-token-parser",
        parser_version="markdown-it-py-3.0.0",
        parse_status=ParseStatus.READY.value,
    )
    db_session.add(version)
    db_session.flush()
    version.parsed_content_location = f"parsed/{version.id}/{version.id}.md"
    version.source_metadata = {
        "kind": "markdown",
        "line_count": 3,
        "sources_path": f"parsed/{version.id}/{version.id}.sources.json",
    }
    db_session.add(
        ProjectMaterialBinding(project_id=project_id, material_id=version.id)
    )
    db_session.commit()

    source_path = (
        tmp_path
        / "materials"
        / "parsed"
        / str(version.id)
        / f"{version.id}.sources.json"
    )
    source_path.parent.mkdir(parents=True)
    (tmp_path / "materials" / version.parsed_content_location).write_bytes(raw)
    source_path.write_text(
        json.dumps(
            {
                "material_id": version.id,
                "normalized_format": "markdown",
                "blocks": parse_markdown(raw).blocks,
            }
        ),
        encoding="utf-8",
    )
    return version


def test_source_requires_real_ready_binding_and_location(
    client, db_session, tmp_path
) -> None:
    headers = _register_and_login(client, "knowledge-source")
    user_id = _user_id(db_session, "knowledge-source")
    project = _project(db_session, user_id, "sources")
    node = _node(client, headers, project.id, "Source node")
    version = _ready_source(db_session, project.id, user_id, tmp_path)

    response = client.post(
        f"/projects/{project.id}/knowledge-nodes/{node['id']}/sources",
        headers=headers,
        json={
            "material_id": version.id,
            "block_index": 1,
            "line_start": 3,
            "line_end": 3,
            "section_path": ["Foundations"],
            "quote": "Markdown graph",
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["material_id"] == version.id
    assert response.json()["quote"] == "Markdown graph"
    assert "quote_hash" not in response.json()


def test_source_rejects_fake_location_and_unbound_version(
    client, db_session, tmp_path
) -> None:
    headers = _register_and_login(client, "knowledge-source-invalid")
    user_id = _user_id(db_session, "knowledge-source-invalid")
    project = _project(db_session, user_id, "invalid-source")
    node = _node(client, headers, project.id, "Source node")
    version = _ready_source(db_session, project.id, user_id, tmp_path)
    db_session.query(ProjectMaterialBinding).filter(
        ProjectMaterialBinding.material_id == version.id
    ).delete()
    db_session.commit()

    response = client.post(
        f"/projects/{project.id}/knowledge-nodes/{node['id']}/sources",
        headers=headers,
        json={
            "material_id": version.id,
            "block_index": 0,
            "line_start": 999,
            "line_end": 999,
            "section_path": [],
        },
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "KNOWLEDGE_SOURCE_INVALID"


def test_knowledge_routes_require_bearer(client) -> None:
    response = client.get("/projects/1/knowledge-nodes")
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "AUTH_REQUIRED"


@pytest.mark.parametrize("invalid_part", ["quote", "location", "changed_body"])
def test_bound_ready_source_still_validates_original_text(
    client, db_session, tmp_path, invalid_part
) -> None:
    headers = _register_and_login(client, "source-validation")
    user_id = _user_id(db_session, "source-validation")
    project = _project(db_session, user_id, "source-validation")
    node = _node(client, headers, project.id, "Source")
    material = _ready_source(db_session, project.id, user_id, tmp_path)
    payload = {
        "material_id": material.id,
        "block_index": 1,
        "line_start": 3,
        "line_end": 3,
        "section_path": ["Foundations"],
        "quote": "Markdown graph",
    }
    if invalid_part == "quote":
        payload["quote"] = "Not present in this material"
    elif invalid_part == "changed_body":
        (tmp_path / "materials" / material.parsed_content_location).write_bytes(
            b"# Foundations\n\nMarkdown graph has changed\n"
        )
    else:
        payload["line_end"] = 99
    response = client.post(
        f"/projects/{project.id}/knowledge-nodes/{node['id']}/sources",
        headers=headers,
        json=payload,
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "KNOWLEDGE_SOURCE_INVALID"
    detail = client.get(
        f"/projects/{project.id}/knowledge-nodes/{node['id']}", headers=headers
    )
    assert detail.status_code == 200
    assert detail.json()["sources"] == []
