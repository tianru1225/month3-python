import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.deps.db import get_db
from app.main import app
from app.config import settings


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    Base.metadata.create_all(bind=engine)

    TestingSessionLocal = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


@pytest.fixture
def client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def configured_auth(monkeypatch):
    monkeypatch.setattr(settings, "api_key", "day69-new-key")
    monkeypatch.setattr(
        settings, "jwt_secret_key", "day119-test-jwt-secret-32-chars-long"
    )
    monkeypatch.setattr(settings, "jwt_access_token_expire_minutes", 30)


@pytest.fixture(autouse=True)
def disable_automatic_model_dispatch(monkeypatch):
    # Existing material tests must never enqueue paid model work.
    from app.services import plan_lifecycle_service, project_material_service
    from app.tasks import material_jobs

    monkeypatch.setattr(project_material_service, "_auto_generate", lambda *args: None)
    monkeypatch.setattr(material_jobs, "_auto_generate", lambda *args: None)
    # Domain tests assume an idle queue. Queue tests restore the real check with fake Redis.
    monkeypatch.setattr(plan_lifecycle_service, "_check_generation_idle", lambda project_id: None)