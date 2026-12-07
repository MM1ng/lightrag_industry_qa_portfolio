from __future__ import annotations

from pathlib import Path

import networkx as nx
import pytest
from fastapi.testclient import TestClient
from industrial_rag.api import create_app
from industrial_rag.config import Settings
from industrial_rag.db.models import KBStatus
from industrial_rag.vector_collections import VectorBackend

from graph_test_support import (
    isolate_database,
    reset_database,
    seed_knowledge_base,
    seed_qdrant_knowledge_base,
)

GRAPHML = "graph_chunk_entity_relation.graphml"


@pytest.fixture(scope="module", autouse=True)
def _isolated_test_db(tmp_path_factory):
    isolate_database(tmp_path_factory.mktemp("graph_api_db") / "test.db")
    yield


@pytest.fixture(autouse=True)
def _fresh_schema():
    reset_database()
    yield


class _Runtime:
    def query(self, question, *, mode, timeout):
        raise AssertionError("graph routes must not call the runtime")

    def close(self):
        pass


def _storage(tmp_path: Path) -> Path:
    storage = tmp_path / "graph-storage"
    storage.mkdir(parents=True, exist_ok=True)
    graph = nx.Graph()
    graph.add_node("Pump", entity_id="离心泵", entity_type="artifact")
    graph.add_node("Bearing", entity_id="轴承", entity_type="component")
    graph.add_node("Seal", entity_id="机械密封", entity_type="component")
    graph.add_edge("Pump", "Bearing", keywords="contains")
    graph.add_edge("Bearing", "Seal", keywords="connected_to")
    nx.write_graphml(graph, storage / GRAPHML)
    return storage


def _app(tmp_path: Path, *, service_api_key: str | None = None) -> tuple[object, str]:
    storage = _storage(tmp_path)
    kb_id = seed_knowledge_base(workspace=storage)
    settings = Settings(api_key="offline-test-key", working_dir=storage, service_api_key=service_api_key)
    app = create_app(settings=settings, runtime_factory=lambda _: _Runtime())
    return app, kb_id


def test_graph_overview_is_bounded_and_user_safe(tmp_path: Path):
    app, kb_id = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview?limit=2")
    assert response.status_code == 200
    body = response.json()
    assert len(body["nodes"]) == 2
    assert body["stats"]["mode"] == "overview"
    assert {"id", "label", "type", "x", "y", "degree"} == set(body["nodes"][0])
    assert "entity_id" not in body["nodes"][0]


def test_graph_neighborhood_matches_entity_and_hops(tmp_path: Path):
    app, kb_id = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(
            f"/v1/knowledge-bases/{kb_id}/graph/neighborhood",
            params={"query": "轴承", "hops": 2},
        )
    assert response.status_code == 200
    assert {node["label"] for node in response.json()["nodes"]} == {"轴承", "离心泵", "机械密封"}


def test_graph_missing_file_returns_public_404(tmp_path: Path):
    kb_id = seed_knowledge_base(workspace=tmp_path / "missing")
    settings = Settings(api_key="offline-test-key", working_dir=tmp_path / "missing")
    app = create_app(settings=settings, runtime_factory=lambda _: _Runtime())
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")
    assert response.status_code == 404
    assert response.json()["code"] == "graph_not_found"


def test_unknown_knowledge_base_is_not_found(tmp_path: Path):
    app, _kb_id = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get("/v1/knowledge-bases/kb-does-not-exist/graph/overview")
    assert response.status_code == 404
    assert response.json()["code"] == "knowledge_base_not_found"


def test_deleted_knowledge_base_is_hidden(tmp_path: Path):
    storage = _storage(tmp_path)
    kb_id = seed_knowledge_base(workspace=storage, status=KBStatus.deleted)
    settings = Settings(api_key="offline-test-key", working_dir=storage)
    app = create_app(settings=settings, runtime_factory=lambda _: _Runtime())
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")
    assert response.status_code == 404
    assert response.json()["code"] == "knowledge_base_not_found"


def test_two_knowledge_bases_render_their_own_graph(tmp_path: Path):
    """The regression this scoping exists for: one KB's graph must not leak into another."""

    storage_a = _storage(tmp_path / "a")
    storage_b = tmp_path / "b"
    storage_b.mkdir(parents=True, exist_ok=True)
    graph = nx.Graph()
    graph.add_node("Valve", entity_id="阀门", entity_type="component")
    nx.write_graphml(graph, storage_b / GRAPHML)

    kb_a = seed_knowledge_base(workspace=storage_a, name="KB A")
    kb_b = seed_knowledge_base(workspace=storage_b, name="KB B")
    settings = Settings(api_key="offline-test-key", working_dir=storage_a)
    app = create_app(settings=settings, runtime_factory=lambda _: _Runtime())

    with TestClient(app) as client:
        response_a = client.get(f"/v1/knowledge-bases/{kb_a}/graph/overview")
        response_b = client.get(f"/v1/knowledge-bases/{kb_b}/graph/overview")

    assert response_a.status_code == 200
    assert response_b.status_code == 200
    assert {node["label"] for node in response_a.json()["nodes"]} == {"离心泵", "轴承", "机械密封"}
    assert {node["label"] for node in response_b.json()["nodes"]} == {"阀门"}


def test_graph_overview_finds_qdrant_generation_workspace(tmp_path: Path):
    storage = tmp_path / "generation-root"
    workspace = storage / "qdrant-g12345678"
    workspace.mkdir(parents=True)
    graph = nx.Graph()
    graph.add_node("Pump", entity_id="离心泵", entity_type="artifact")
    nx.write_graphml(graph, workspace / GRAPHML)
    kb_id = seed_qdrant_knowledge_base(workspace=workspace, generation="g12345678")
    settings = Settings(
        api_key="offline-test-key",
        working_dir=storage,
        vector_backend=VectorBackend.qdrant,
        qdrant_url="http://127.0.0.1:17333",
    )
    with TestClient(create_app(settings=settings, runtime_factory=lambda _: _Runtime())) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")
    assert response.status_code == 200
    assert response.json()["nodes"][0]["label"] == "离心泵"


def test_graph_native_returns_lightrag_pyvis_document(tmp_path: Path):
    app, kb_id = _app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/native?limit=2")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "vis-network" in response.text
    assert "Pump" in response.text


def test_graph_is_public_for_browser_but_admin_document_reads_are_protected(tmp_path: Path):
    app, kb_id = _app(tmp_path, service_api_key="service-secret")
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")
        protected = client.get("/v1/knowledge-bases/kb-1/documents")
    assert response.status_code == 200
    assert protected.status_code == 401


def test_graph_unreadable_file_returns_public_503(tmp_path: Path):
    storage = tmp_path / "broken-storage"
    storage.mkdir()
    (storage / GRAPHML).write_text("not graphml", encoding="utf-8")
    kb_id = seed_knowledge_base(workspace=storage)
    app = create_app(
        settings=Settings(api_key="offline-test-key", working_dir=storage),
        runtime_factory=lambda _: _Runtime(),
    )
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")
    assert response.status_code == 503
    assert response.json()["code"] == "graph_unreadable"


def _qdrant_app(tmp_path: Path) -> tuple[object, str]:
    """A Qdrant-backed KB whose generation has no GraphML on disk."""
    storage = tmp_path / "qdrant-only-root"
    workspace = storage / "qdrant-gtest0001"
    workspace.mkdir(parents=True)
    kb_id = seed_qdrant_knowledge_base(workspace=workspace, generation="gtest0001")
    settings = Settings(
        api_key="offline-test-key",
        working_dir=storage,
        vector_backend=VectorBackend.qdrant,
        qdrant_url="http://127.0.0.1:17333",
    )
    return create_app(settings=settings, runtime_factory=lambda _: _Runtime()), kb_id


def test_graph_overview_falls_back_to_qdrant_collections(tmp_path: Path, monkeypatch):
    from industrial_rag.routers import graph as graph_router

    graph = nx.Graph()
    graph.add_node("Pump", entity_name="Pump", entity_type="artifact", description="离心泵")
    graph.add_node("Bearing", entity_name="Bearing", entity_type="artifact")
    graph.add_edge("Pump", "Bearing", keywords="contains")

    async def _fake_loader(settings):
        return graph, "fingerprint"

    monkeypatch.setattr(graph_router.qdrant_graph_reader, "load_graph_from_qdrant", _fake_loader)
    app, kb_id = _qdrant_app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")

    assert response.status_code == 200
    payload = response.json()
    assert {node["label"] for node in payload["nodes"]} == {"Pump", "Bearing"}
    assert payload["stats"]["edge_count"] == 1
    assert payload["edges"][0]["label"] == "contains"


def test_graph_overview_returns_404_when_qdrant_collections_are_missing(
    tmp_path: Path, monkeypatch
):
    from industrial_rag.routers import graph as graph_router

    async def _missing(settings):
        raise FileNotFoundError("Qdrant collection is missing: entities")

    monkeypatch.setattr(graph_router.qdrant_graph_reader, "load_graph_from_qdrant", _missing)
    app, kb_id = _qdrant_app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")

    assert response.status_code == 404
    assert response.json()["code"] == "graph_not_found"


def test_graph_overview_returns_404_when_qdrant_graph_is_empty(tmp_path: Path, monkeypatch):
    from industrial_rag.routers import graph as graph_router

    async def _empty(settings):
        return nx.Graph(), "empty-fingerprint"

    monkeypatch.setattr(graph_router.qdrant_graph_reader, "load_graph_from_qdrant", _empty)
    app, kb_id = _qdrant_app(tmp_path)
    with TestClient(app) as client:
        response = client.get(f"/v1/knowledge-bases/{kb_id}/graph/overview")

    assert response.status_code == 404
    assert response.json()["code"] == "graph_not_found"


def test_graph_explore_overview_and_neighborhood_return_enriched_payload(tmp_path: Path):
    storage = tmp_path / "explore-storage"
    storage.mkdir(parents=True, exist_ok=True)
    graph = nx.Graph()
    graph.add_node(
        "G8600",
        entity_id="FusionServer G8600 V7",
        entity_type="UNKNOWN",
        description="旗舰 AI 服务器",
    )
    graph.add_node(
        "GPU",
        entity_id="GPU",
        entity_type="UNKNOWN",
        description="支持 8 GPU 加速模组",
    )
    graph.add_node(
        "Power",
        entity_id="3000W Titanium PSU",
        entity_type="UNKNOWN",
        description="钛金热插拔电源模块",
    )
    graph.add_edge(
        "G8600",
        "GPU",
        keywords="supports",
        description="G8600 V7 支持 8 GPU 模组",
        weight=2.5,
    )
    graph.add_edge("GPU", "Power", keywords="powered_by", description="GPU 由电源模块供电")
    nx.write_graphml(graph, storage / GRAPHML)

    kb_id = seed_knowledge_base(workspace=storage)
    app = create_app(
        settings=Settings(api_key="offline-test-key", working_dir=storage),
        runtime_factory=lambda _: _Runtime(),
    )
    with TestClient(app) as client:
        overview = client.get(f"/v1/knowledge-bases/{kb_id}/graph/explore?limit=2")
        neighborhood = client.get(
            f"/v1/knowledge-bases/{kb_id}/graph/explore",
            params={"query": "GPU", "hops": 1},
        )
        missing = client.get(
            f"/v1/knowledge-bases/{kb_id}/graph/explore",
            params={"query": "NonExistentEntity", "hops": 1},
        )

    assert overview.status_code == 200
    ov = overview.json()
    assert len(ov["nodes"]) == 2
    assert ov["stats"]["total_node_count"] == 3
    assert ov["stats"]["total_edge_count"] == 2
    assert ov["stats"]["mode"] == "overview"
    assert {"id", "label", "type", "x", "y", "degree", "description", "color"} <= set(ov["nodes"][0])
    assert any(node["type"] == "部件(推断)" and node["color"].startswith("#") for node in ov["nodes"])

    assert neighborhood.status_code == 200
    nb = neighborhood.json()
    assert nb["stats"]["mode"] == "neighborhood"
    assert nb["stats"]["center_node_id"] == "GPU"
    assert nb["stats"]["node_count"] == 3
    assert any(edge["weight"] == 2.5 and "G8600 V7 支持" in edge["description"] for edge in nb["edges"])

    assert missing.status_code == 200
    assert missing.json()["stats"]["node_count"] == 0
    assert missing.json()["stats"]["center_node_id"] is None


def test_graph_explore_limit_zero_returns_full_graph_and_fast_layout(tmp_path: Path):
    storage = tmp_path / "full-explore-storage"
    storage.mkdir(parents=True, exist_ok=True)
    graph = nx.Graph()
    for idx in range(340):
        graph.add_node(
            f"Node{idx}",
            entity_id=f"Device {idx}",
            entity_type="UNKNOWN",
            description=f"Component {idx}",
        )
        if idx > 0:
            graph.add_edge("Node0", f"Node{idx}", keywords="links_to")
    nx.write_graphml(graph, storage / GRAPHML)

    kb_id = seed_knowledge_base(workspace=storage)
    app = create_app(
        settings=Settings(api_key="offline-test-key", working_dir=storage),
        runtime_factory=lambda _: _Runtime(),
    )
    with TestClient(app) as client:
        full_resp = client.get(f"/v1/knowledge-bases/{kb_id}/graph/explore?limit=0")
        capped_resp = client.get(f"/v1/knowledge-bases/{kb_id}/graph/explore?limit=300")

    assert full_resp.status_code == 200
    full_json = full_resp.json()
    assert full_json["stats"]["node_count"] == 340
    assert full_json["stats"]["total_node_count"] == 340
    assert full_json["stats"]["edge_count"] == 339
    assert full_json["stats"]["total_edge_count"] == 339
    assert len(full_json["nodes"]) == 340
    assert len(full_json["edges"]) == 339
    # Hub node stays at origin under golden spiral layout and every node gets finite coords
    hub = next(n for n in full_json["nodes"] if n["id"] == "Node0")
    assert hub["x"] == 0.0 and hub["y"] == 0.0

    assert capped_resp.status_code == 200
    assert capped_resp.json()["stats"]["node_count"] == 300
