# ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ========= Copyright 2025-2026 @ Eigent.ai All Rights Reserved. =========

"""Cross-user isolation for Space and Project endpoints.

Two synthetic accounts share one database. Every "B must not reach A's data"
assertion is paired with an "A can reach its own data" control, so a wholesale
routing failure cannot masquerade as working isolation.
"""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine, select

from app.core.database import session as database_session
from app.domains.space.api.space_controller import router
from app.model.project import Project
from app.model.space import Space
from app.shared.auth import auth_must

USER_A = 7
USER_B = 8

SPACE_A = "space-a"
PROJECT_A = "project-a"


@pytest.fixture
def api():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    for model in (Space, Project):
        model.__table__.create(engine)

    with Session(engine) as db:
        db.add(Space(id=SPACE_A, user_id=str(USER_A), name="A private space"))
        db.flush()
        db.add(
            Project(
                id=PROJECT_A,
                space_id=SPACE_A,
                user_id=str(USER_A),
                name="A private project",
            )
        )
        db.commit()

    app = FastAPI()
    app.include_router(router)

    def fixture_session():
        with Session(engine) as db:
            yield db

    current = {"id": USER_A}

    def act_as(user_id: int) -> None:
        current["id"] = user_id

    app.dependency_overrides[database_session] = fixture_session
    app.dependency_overrides[auth_must] = lambda: SimpleNamespace(id=current["id"])

    with TestClient(app) as test_client:
        yield SimpleNamespace(client=test_client, act_as=act_as, engine=engine)


def _space_exists(engine, space_id: str) -> bool:
    with Session(engine) as db:
        return db.get(Space, space_id) is not None


def _project_count(engine) -> int:
    with Session(engine) as db:
        return len(db.exec(select(Project)).all())


def test_owner_reads_own_space(api):
    """Control: isolation must not come from the route simply being broken."""
    api.act_as(USER_A)
    response = api.client.get(f"/spaces/{SPACE_A}")
    assert response.status_code == 200
    assert response.json()["id"] == SPACE_A


def test_other_user_cannot_read_space(api):
    api.act_as(USER_B)
    assert api.client.get(f"/spaces/{SPACE_A}").status_code == 404


def test_space_list_excludes_other_users(api):
    api.act_as(USER_B)
    listed = api.client.get("/spaces").json()
    assert SPACE_A not in [space["id"] for space in listed]


def test_other_user_cannot_update_space(api):
    api.act_as(USER_B)
    response = api.client.patch(f"/spaces/{SPACE_A}", json={"name": "hijacked"})
    assert response.status_code in (403, 404)

    api.act_as(USER_A)
    assert api.client.get(f"/spaces/{SPACE_A}").json()["name"] == "A private space"


def test_other_user_cannot_delete_space(api):
    api.act_as(USER_B)
    response = api.client.delete(f"/spaces/{SPACE_A}")
    assert response.status_code in (403, 404)
    assert _space_exists(api.engine, SPACE_A)


def test_other_user_cannot_list_space_projects(api):
    api.act_as(USER_A)
    assert api.client.get(f"/spaces/{SPACE_A}/projects").status_code == 200

    api.act_as(USER_B)
    assert api.client.get(f"/spaces/{SPACE_A}/projects").status_code == 404


def test_other_user_cannot_create_project_in_space(api):
    before = _project_count(api.engine)

    api.act_as(USER_B)
    response = api.client.post(
        f"/spaces/{SPACE_A}/projects", json={"name": "injected project"}
    )
    assert response.status_code in (403, 404)
    assert _project_count(api.engine) == before


def test_other_user_cannot_update_project(api):
    api.act_as(USER_B)
    response = api.client.patch(
        f"/spaces/{SPACE_A}/projects/{PROJECT_A}", json={"name": "hijacked project"}
    )
    assert response.status_code in (403, 404)

    with Session(api.engine) as db:
        assert db.get(Project, PROJECT_A).name == "A private project"
