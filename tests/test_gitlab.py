from __future__ import annotations

from typing import Any

import urirun
import urirun_connector_gitlab.core as core


class FakeClient:
    def __init__(self) -> None:
        self.branch: dict[str, Any] | None = {"name": "fix", "commit": {"id": "a" * 40}}
        self.mr = {"iid": 7, "sha": "a" * 40, "state": "opened"}

    def request(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any, dict[str, str]]:
        if "/merge_requests/" in path:
            if method == "PUT":
                self.mr["state"] = "closed"
            return 200, dict(self.mr), {}
        if "/repository/branches/" in path:
            if method == "DELETE":
                self.branch = None
                return 204, {}, {}
            return (200, dict(self.branch), {}) if self.branch else (404, {}, {})
        raise AssertionError((method, path, kwargs))


def test_close_and_delete_return_normalized_readback_receipts(monkeypatch: Any) -> None:
    client = FakeClient()
    monkeypatch.setattr(core, "_client", lambda: client)
    closed = core.close_change_request("group", "repo", 7, "a" * 40, "plan:close")
    assert closed["ok"] and closed["schema"] == "urirun.forge-operation-receipt/v1"
    deleted = core.delete_branch("group", "repo", "fix", "a" * 40, "plan:delete")
    assert deleted["ok"] and deleted["observed_after"] == "absent"


def test_bindings_and_manifest_cover_same_routes() -> None:
    bindings = urirun.compile_registry(core.urirun_bindings())
    routes = {row["uri"] for row in urirun.list_routes(bindings)}
    assert routes == set(core.connector_manifest()["routes"])


def test_mutation_rejects_missing_idempotency() -> None:
    result = core.delete_branch("group", "repo", "fix", "a" * 40, "")
    assert result["ok"] is False


def test_account_twin_maps_groups_and_projects(monkeypatch: Any) -> None:
    class TwinClient:
        def request(self, method: str, path: str, **kwargs: Any) -> tuple[int, Any, dict[str, str]]:
            if path == "/user":
                return 200, {"id": 1, "username": "tom", "name": "Tom"}, {}
            if path == "/groups":
                return 200, [{"id": 2, "full_path": "subactor", "visibility": "private"}], {}
            if path == "/projects":
                return 200, [{"id": 3, "path_with_namespace": "subactor/core", "default_branch": "main",
                              "visibility": "private", "namespace": {"id": 2}, "issues_enabled": True}], {}
            raise AssertionError(path)

    monkeypatch.setattr(core, "_client", TwinClient)
    result = core.account_query_twin()
    assert result["ok"] and result["counts"] == {"scopes": 1, "repositories": 1}
    assert result["twin_fact"]["twin_type"] == "forge.account"
    assert result["mutation_attempted"] is False
