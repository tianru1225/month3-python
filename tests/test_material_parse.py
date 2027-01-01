import json
from hashlib import sha256

import pytest
from sqlalchemy.orm import Session

from app.models.material import Material, ParseStatus
from app.parsers.markdown_parser import parse_markdown
from app.repositories.material_repository import mark_material_queued
from app.services import material_service
from app.services.material_gate import read_material_snapshot
from app.services.material_service import process_material


NOTES = (
    "# Python 字典\r\n"
    "### 读取\r\n"
    "- get 在缺键时返回指定的默认值。\r\n"
    "- 读取不会插入新键。\r\n"
    "\r\n"
    "```python\r\n"
    "# 这里是注释\r\n"
    "print({}.get('score', 0))\r\n"
    "```\r\n"
    "\r\n"
    "### 写入\r\n"
    "| 调用 | 缺键时 |\r\n"
    "| --- | --- |\r\n"
    "| setdefault | 插入默认值 |\r\n"
).encode("utf-8")


@pytest.fixture(autouse=True)
def isolated_material_storage(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(
        material_service,
        "MATERIAL_STORAGE_DIR",
        tmp_path / "materials",
    )


def _register_and_login(client, username: str) -> dict[str, str]:
    password = "day130-parse-password"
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


def _upload(client, headers, content: bytes = b"# Root\n\nbody\n") -> dict:
    response = client.post(
        "/materials",
        headers=headers,
        data={"name": "解析测试资料"},
        files={"file": ("guide.md", content, "text/markdown")},
    )
    assert response.status_code == 201
    return response.json()


def _queued_version(db_session: Session, body: dict) -> Material:
    version = db_session.get(Material, body["material_id"])
    assert version is not None
    mark_material_queued(db_session, version, job_id="test-job-id")
    return version


def test_parser_emits_structured_list_and_table_blocks() -> None:
    document = parse_markdown(
        b"# Root\n\n- one\n- two\n\n| name | value |\n| --- | --- |\n| a | b |\n"
    )
    assert [block["type"] for block in document.blocks] == [
        "heading",
        "list",
        "table",
    ]
    assert document.blocks[1]["source"]["section_path"] == ["Root"]


def test_parser_keeps_code_block_and_ignores_inner_heading() -> None:
    document = parse_markdown(
        b"# Root\n\n```python\n# not a heading\nprint('ok')\n```\n"
    )
    assert [block["type"] for block in document.blocks] == [
        "heading",
        "code_block",
    ]
    assert len(document.headings) == 1


def test_source_locations_round_trip_for_skipped_headings_and_crlf() -> None:
    document = parse_markdown(NOTES)
    assert document.text.encode() == NOTES
    assert document.line_count == 14
    assert [h["section_path"] for h in document.headings] == [
        ["Python 字典"], ["Python 字典", "读取"], ["Python 字典", "写入"],
    ]
    lines = document.text.split("\r\n")
    expected = [
        # markdown-it-py includes the trailing blank line in the list token.
        ("heading", 1, 1), ("heading", 2, 2), ("list", 3, 5),
        ("code_block", 6, 9), ("heading", 11, 11), ("table", 12, 14),
    ]
    for block, (kind, start, end) in zip(document.blocks, expected, strict=True):
        assert (block["type"], block["line_start"], block["line_end"]) == (kind, start, end)
        path = [] if start == 1 else ["读取" if start < 11 else "写入"]
        assert block["source"] == {
            "line_start": start, "line_end": end, "section_path": ["Python 字典", *path]
        }
        assert block["text"] == "\r\n".join(lines[start - 1:end])
        assert document.text[block["char_start"]:block["char_end"]] == block["text"]

    special = parse_markdown("甲\u2028乙\r\r# 丙".encode())
    assert special.blocks[0]["text"] == "甲\u2028乙"
    assert special.blocks[1]["line_start"] == 3


def test_worker_processing_writes_ready_result(client, db_session) -> None:
    headers = _register_and_login(client, "worker-ready")
    content = NOTES
    body = _upload(client, headers, content)
    version = _queued_version(db_session, body)

    process_material(db_session, version)

    assert version.parse_status == ParseStatus.READY.value
    assert version.parse_job_id == "test-job-id"
    assert version.parser_name == "markdown-token-parser"
    parsed_path = (
        material_service.MATERIAL_STORAGE_DIR / version.parsed_content_location
    )
    assert parsed_path.read_bytes() == content
    source_map = json.loads(
        parsed_path.with_suffix(".sources.json").read_text(encoding="utf-8")
    )
    assert source_map["material_id"] == version.id
    assert source_map["content_hash"] == version.content_hash == sha256(content).hexdigest()
    sources = parsed_path.with_suffix(".sources.json")
    assert version.source_metadata["sources_hash"] == sha256(sources.read_bytes()).hexdigest()
    root = material_service.MATERIAL_STORAGE_DIR
    snapshot = read_material_snapshot(version, storage_dir=root)
    assert snapshot is not None
    assert snapshot.material_id == version.id
    assert snapshot.content_hash == version.content_hash
    assert snapshot.text.encode() == content
    assert snapshot.blocks == parse_markdown(content).blocks

    parsed_path.write_bytes(content.replace(b"score", b"other"))
    assert read_material_snapshot(version, storage_dir=root) is None
    parsed_path.write_bytes(content)
    source_map["blocks"][-1]["source"]["line_start"] += 1
    sources.write_text(json.dumps(source_map, ensure_ascii=False), encoding="utf-8")
    assert read_material_snapshot(version, storage_dir=root) is None


@pytest.mark.parametrize(
    ("content", "error_code"),
    [
        (b"", "MATERIAL_CONTENT_EMPTY"),
        (b"\xff\xfe", "MATERIAL_SOURCE_INVALID_UTF8"),
        (b"# different", "MATERIAL_SOURCE_CHANGED"),
        (b"[ref]: https://example.org\n", "MATERIAL_NO_SOURCE_BLOCKS"),
    ],
)
def test_worker_processing_persists_content_failure(
    client,
    db_session,
    content: bytes,
    error_code: str,
) -> None:
    headers = _register_and_login(client, f"worker-{error_code.lower()}")
    original = content if error_code == "MATERIAL_NO_SOURCE_BLOCKS" else b"# placeholder"
    body = _upload(client, headers, original)
    version = _queued_version(db_session, body)
    source_path = material_service.MATERIAL_STORAGE_DIR / version.storage_object_key
    source_path.write_bytes(content)

    process_material(db_session, version)

    assert version.parse_status == ParseStatus.FAILED.value
    assert version.parse_error_code == error_code
    assert version.processed_at is not None
    assert version.parsed_content_location is None
    assert version.source_metadata is None
    directory = material_service.MATERIAL_STORAGE_DIR / "parsed" / str(version.id)
    assert not (directory / "content.md").exists()
    assert not (directory / "content.sources.json").exists()
    assert read_material_snapshot(version, storage_dir=material_service.MATERIAL_STORAGE_DIR) is None


def test_worker_processing_persists_missing_source(client, db_session) -> None:
    headers = _register_and_login(client, "worker-missing-source")
    body = _upload(client, headers)
    version = _queued_version(db_session, body)
    source_path = material_service.MATERIAL_STORAGE_DIR / version.storage_object_key
    source_path.unlink()

    process_material(db_session, version)

    assert version.parse_status == ParseStatus.FAILED.value
    assert version.parse_error_code == "MATERIAL_SOURCE_NOT_FOUND"


def test_worker_unexpected_error_is_persisted_and_raised(
    client,
    db_session,
    monkeypatch,
) -> None:
    headers = _register_and_login(client, "worker-unexpected-error")
    body = _upload(client, headers)
    version = _queued_version(db_session, body)

    def fail_parser(content: bytes):
        raise RuntimeError("unexpected parser failure")

    monkeypatch.setattr(material_service, "parse_markdown", fail_parser)

    with pytest.raises(RuntimeError, match="material parse worker failed"):
        process_material(db_session, version)

    assert version.parse_status == ParseStatus.FAILED.value
    assert version.parse_error_code == "MATERIAL_PARSE_ERROR"
