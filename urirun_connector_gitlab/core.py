"""GitLab adapter for the provider-neutral forge operation contract."""

from __future__ import annotations

import importlib
import os
import urllib.parse
from importlib.metadata import version
from typing import Any

import urirun
from urirun_connector_forge import (
    ForgeHttpClient,
    account_twin,
    operation_receipt,
    repository_identity,
    require_ref,
    require_sha,
    twin_fact,
)

CONNECTOR_ID = "gitlab"
_make_connector = getattr(urirun, "connector", None) or importlib.import_module(
    "urirun._connector"
).connector
_load_manifest = getattr(urirun, "load_manifest", None) or importlib.import_module(
    "urirun._connector"
).load_manifest
conn = _make_connector(CONNECTOR_ID, scheme="gitlab")


def _client() -> ForgeHttpClient:
    reference = os.environ.get("GITLAB_TOKEN_REF", "getv://GITLAB_TOKEN").strip()
    if not reference.startswith(("getv://", "secret://", "{getv:", "{secret:")):
        raise RuntimeError("gitlab_token_ref_invalid")
    token = urirun.resolve_secret(
        reference, secret_allow=os.environ.get("URIRUN_SECRET_ALLOW", reference)
    )
    if not token:
        raise RuntimeError("gitlab_auth_unavailable")
    return ForgeHttpClient(
        os.environ.get("GITLAB_API_URL", "https://gitlab.com/api/v4"),
        {"PRIVATE-TOKEN": token},
    )


def _project(namespace: str, repository: str) -> str:
    repository_identity(namespace, repository)
    return urllib.parse.quote(f"{namespace}/{repository}", safe="")


def _mutation_inputs(branch: str, expected_head: str, idempotency_key: str) -> tuple[str, str]:
    if not idempotency_key.strip():
        raise ValueError("forge_idempotency_key_required")
    return require_ref(branch), require_sha(expected_head)


@conn.handler("auth/query/status", isolated=True, meta={"label": "GitLab authentication status"})
def auth_status() -> dict[str, Any]:
    try:
        _, user, _ = _client().request("GET", "/user")
        return urirun.ok(authenticated=True, provider="gitlab", username=user.get("username", ""))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), authenticated=False, provider="gitlab")


def _pages(client: ForgeHttpClient, path: str, query: dict[str, Any], max_items: int) -> tuple[list[Any], bool, int]:
    rows: list[Any] = []
    page = 1
    requests = 0
    while len(rows) < max_items:
        _, payload, headers = client.request("GET", path, query={**query, "page": page, "per_page": min(100, max_items - len(rows))})
        requests += 1
        rows.extend(payload)
        next_page = str(headers.get("X-Next-Page") or headers.get("x-next-page") or "")
        if not next_page:
            return rows[:max_items], True, requests
        page = int(next_page)
    return rows[:max_items], False, requests


@conn.handler("account/query/twin", isolated=True, meta={"label": "Map visible GitLab account resources"})
def account_query_twin(max_items: int = 1000, instance_id: str = "") -> dict[str, Any]:
    """Return a bounded, secret-free account twin; never reads repository contents."""
    try:
        if not 1 <= int(max_items) <= 5000:
            raise ValueError("forge_twin_limit_invalid")
        client = _client()
        _, user, _ = client.request("GET", "/user")
        groups, groups_complete, group_requests = _pages(
            client, "/groups", {"min_access_level": 10, "order_by": "id"}, int(max_items)
        )
        projects, projects_complete, project_requests = _pages(
            client, "/projects", {"membership": "true", "simple": "true", "order_by": "id"}, int(max_items)
        )
        api_url = os.environ.get("GITLAB_API_URL", "https://gitlab.com/api/v4")
        binding = instance_id.strip() or urllib.parse.urlparse(api_url).netloc or "gitlab"
        twin = account_twin(
            provider="gitlab", instance_id=binding,
            subject={"id": str(user.get("id", "")), "username": user.get("username", ""),
                     "display_name": user.get("name", ""), "account_type": "user"},
            scopes=[{
                "id": f"group:{row.get('id')}", "name": row.get("full_path") or row.get("path", ""),
                "kind": "group", "role": str(row.get("access_level", "member")),
                "private": row.get("visibility") == "private", "url": row.get("web_url", ""),
                "parent_id": f"group:{row.get('parent_id')}" if row.get("parent_id") else "",
            } for row in groups],
            repositories=[{
                "id": f"project:{row.get('id')}", "full_name": row.get("path_with_namespace", ""),
                "scope_id": f"namespace:{(row.get('namespace') or {}).get('id', '')}", "project_id": "",
                "default_branch": row.get("default_branch") or "", "visibility": row.get("visibility", ""),
                "archived": bool(row.get("archived")), "fork": bool(row.get("forked_from_project")),
                "url": row.get("web_url", ""), "updated_at": row.get("last_activity_at", ""),
                "size_bytes": int((row.get("statistics") or {}).get("repository_size") or 0),
                "features": [name for name, enabled in {
                    "issues": row.get("issues_enabled"), "merge_requests": row.get("merge_requests_enabled"),
                    "wiki": row.get("wiki_enabled"), "pipelines": row.get("jobs_enabled"),
                }.items() if enabled],
            } for row in projects],
            capabilities={"groups": True, "merge_requests": True, "pipelines": True,
                          "self_managed": "gitlab.com" not in binding.lower()},
            complete=groups_complete and projects_complete,
            requests=1 + group_requests + project_requests,
        )
        return urirun.ok(**twin, twin_fact=twin_fact(twin, "gitlab://host/account/query/twin"))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab", mutation_attempted=False)


@conn.handler("repository/query/snapshot", isolated=True, meta={"label": "GitLab repository snapshot"})
def repository_snapshot(namespace: str = "", repository: str = "") -> dict[str, Any]:
    try:
        project = _project(namespace, repository)
        client = _client()
        _, metadata, _ = client.request("GET", f"/projects/{project}")
        _, branches, branch_headers = client.request(
            "GET", f"/projects/{project}/repository/branches", query={"per_page": 100}
        )
        _, changes, change_headers = client.request(
            "GET",
            f"/projects/{project}/merge_requests",
            query={"state": "opened", "per_page": 100},
        )
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab")
    return urirun.ok(
        schema="urirun.forge-repository-snapshot/v1",
        provider="gitlab",
        repository=f"{namespace}/{repository}",
        default_branch=metadata.get("default_branch", ""),
        branches=[
            {
                "name": row.get("name", ""),
                "head_sha": row.get("commit", {}).get("id", ""),
                "merged": bool(row.get("merged")),
                "protected": bool(row.get("protected")),
            }
            for row in branches
        ],
        change_requests=[
            {
                "number": row.get("iid"),
                "title": row.get("title", ""),
                "head_branch": row.get("source_branch", ""),
                "head_sha": row.get("sha", ""),
                "base_branch": row.get("target_branch", ""),
                "draft": bool(row.get("draft") or row.get("work_in_progress")),
                "mergeability": row.get("detailed_merge_status", row.get("merge_status", "unknown")),
                "check_state": (row.get("head_pipeline") or {}).get("status", "missing"),
                "url": row.get("web_url", ""),
            }
            for row in changes
        ],
        complete=not branch_headers.get("X-Next-Page") and not change_headers.get("X-Next-Page"),
    )


@conn.handler("change-request/command/close", isolated=True, meta={"label": "Close GitLab merge request"})
def close_change_request(
    namespace: str = "",
    repository: str = "",
    number: int = 0,
    expected_head: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    try:
        head = require_sha(expected_head)
        if int(number) < 1 or not idempotency_key:
            raise ValueError("forge_change_request_input_invalid")
        project = _project(namespace, repository)
        client = _client()
        path = f"/projects/{project}/merge_requests/{int(number)}"
        _, before, _ = client.request("GET", path)
        if before.get("sha") != head:
            raise ValueError("forge_expected_head_changed")
        already = before.get("state") == "closed"
        if not already:
            client.request("PUT", path, body={"state_event": "close"}, expected=(200,))
        _, after, _ = client.request("GET", path)
        if after.get("state") != "closed":
            raise RuntimeError("forge_readback_failed")
        receipt = operation_receipt(
            provider="gitlab",
            operation="forge.change_request.close",
            repository=f"{namespace}/{repository}",
            expected_head=head,
            observed_before=str(before.get("state", "unknown")),
            observed_after="closed",
            idempotency_key=idempotency_key,
            evidence_uri="gitlab://host/change-request/query/state",
            status="already_satisfied" if already else "validated",
        )
        return urirun.ok(**receipt)
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab")


def _branch_state(client: ForgeHttpClient, project: str, branch: str) -> tuple[int, Any]:
    status, payload, _ = client.request(
        "GET",
        f"/projects/{project}/repository/branches/{urllib.parse.quote(branch, safe='')}",
        expected=(200, 404),
    )
    return status, payload


@conn.handler("branch/command/archive", isolated=True, meta={"label": "Archive GitLab branch as tag"})
def archive_branch(
    namespace: str = "", repository: str = "", branch: str = "", expected_head: str = "",
    tag: str = "", idempotency_key: str = "",
) -> dict[str, Any]:
    try:
        branch, head = _mutation_inputs(branch, expected_head, idempotency_key)
        tag = require_ref(tag)
        project = _project(namespace, repository)
        client = _client()
        status, current = _branch_state(client, project, branch)
        if status != 200 or current.get("commit", {}).get("id") != head:
            raise ValueError("forge_expected_head_changed")
        tag_path = f"/projects/{project}/repository/tags/{urllib.parse.quote(tag, safe='')}"
        tag_status, existing, _ = client.request("GET", tag_path, expected=(200, 404))
        already = tag_status == 200
        if already and existing.get("commit", {}).get("id") != head:
            raise ValueError("forge_archive_conflict")
        if not already:
            client.request("POST", f"/projects/{project}/repository/tags", body={"tag_name": tag, "ref": head}, expected=(201,))
        _, verified, _ = client.request("GET", tag_path)
        if verified.get("commit", {}).get("id") != head:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitlab", operation="forge.branch.archive", repository=f"{namespace}/{repository}",
            expected_head=head, observed_before="tag_present" if already else "tag_absent",
            observed_after="tag_present", idempotency_key=idempotency_key,
            evidence_uri="gitlab://host/tag/query/ref", status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab")


@conn.handler("branch/command/delete", isolated=True, meta={"label": "Delete GitLab branch"})
def delete_branch(
    namespace: str = "", repository: str = "", branch: str = "", expected_head: str = "",
    idempotency_key: str = "",
) -> dict[str, Any]:
    try:
        branch, head = _mutation_inputs(branch, expected_head, idempotency_key)
        project = _project(namespace, repository)
        client = _client()
        status, current = _branch_state(client, project, branch)
        if status == 404:
            already = True
        else:
            already = False
            if current.get("commit", {}).get("id") != head:
                raise ValueError("forge_expected_head_changed")
            client.request("DELETE", f"/projects/{project}/repository/branches/{urllib.parse.quote(branch, safe='')}", expected=(204,))
        verified, _ = _branch_state(client, project, branch)
        if verified != 404:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitlab", operation="forge.branch.delete", repository=f"{namespace}/{repository}",
            expected_head=head, observed_before="absent" if already else "present", observed_after="absent",
            idempotency_key=idempotency_key, evidence_uri="gitlab://host/branch/query/ref",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab")


@conn.handler("branch/command/restore", isolated=True, meta={"label": "Restore GitLab branch"})
def restore_branch(
    namespace: str = "", repository: str = "", branch: str = "", expected_head: str = "",
    tag: str = "", idempotency_key: str = "",
) -> dict[str, Any]:
    try:
        branch, head = _mutation_inputs(branch, expected_head, idempotency_key)
        tag = require_ref(tag)
        project = _project(namespace, repository)
        client = _client()
        _, archived, _ = client.request("GET", f"/projects/{project}/repository/tags/{urllib.parse.quote(tag, safe='')}")
        if archived.get("commit", {}).get("id") != head:
            raise ValueError("forge_archive_head_changed")
        status, current = _branch_state(client, project, branch)
        already = status == 200
        if already and current.get("commit", {}).get("id") != head:
            raise ValueError("forge_restore_conflict")
        if not already:
            client.request("POST", f"/projects/{project}/repository/branches", body={"branch": branch, "ref": head}, expected=(201,))
        _, verified = _branch_state(client, project, branch)
        if verified.get("commit", {}).get("id") != head:
            raise RuntimeError("forge_readback_failed")
        return urirun.ok(**operation_receipt(
            provider="gitlab", operation="forge.branch.restore", repository=f"{namespace}/{repository}",
            expected_head=head, observed_before="present" if already else "absent", observed_after="present",
            idempotency_key=idempotency_key, evidence_uri="gitlab://host/branch/query/ref",
            status="already_satisfied" if already else "validated",
        ))
    except (RuntimeError, ValueError) as error:
        return urirun.fail(str(error), provider="gitlab")


@conn.handler("doctor/query/report", isolated=True, meta={"label": "GitLab connector readiness"})
def doctor() -> dict[str, Any]:
    return urirun.ok(connector=CONNECTOR_ID, version=_version(), status="ready")


def _version() -> str:
    try:
        return version("urirun-connector-gitlab")
    except Exception:
        return "0.2.0"


def urirun_bindings() -> dict[str, Any]:
    return conn.bindings()


def connector_manifest() -> dict[str, Any]:
    return conn.manifest(_load_manifest(__package__))


def main(argv: list[str] | None = None) -> int:
    return conn.cli(argv, manifest_prose=_load_manifest(__package__))
