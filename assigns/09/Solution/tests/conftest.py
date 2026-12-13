from __future__ import annotations

import pytest

from dbservice import create_app


@pytest.fixture
def client():
    app = create_app()
    app.config.update(TESTING=True)
    return app.test_client()


def create_program(client, name="Example", source="1 + 2"):
    response = client.post("/api/v1/programs", json={"name": name, "source": source})
    assert response.status_code == 201
    return response.get_json()["program"]


def create_collection(client, name="Checks"):
    response = client.post("/api/v1/collections", json={"name": name})
    assert response.status_code == 201
    return response.get_json()["collection"]
