from typing import Any

import pytest
from httpx import AsyncClient

from app.core import constants
from app.repositories.task_repository import TaskRepository
from app.services import task_service as task_service_module
from tests.conftest import InMemoryAsyncRedis


async def _register_and_login(
    client: AsyncClient, email: str, full_name: str, password: str = "password123"
) -> tuple[int, dict[str, str], dict[str, str]]:
    reg = await client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "full_name": full_name,
            "password": password,
        },
    )
    assert reg.status_code == 201
    user_id = reg.json()["id"]

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert login.status_code == 200
    tokens = login.json()
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    return user_id, headers, tokens


async def _setup_project_env(client: AsyncClient) -> dict[str, Any]:
    owner_id, owner_h, owner_tokens = await _register_and_login(
        client, "d6_owner@example.com", "Owner Six"
    )
    editor_id, editor_h, editor_tokens = await _register_and_login(
        client, "d6_editor@example.com", "Editor Six"
    )
    viewer_id, viewer_h, viewer_tokens = await _register_and_login(
        client, "d6_viewer@example.com", "Viewer Six"
    )

    ws_id = (
        await client.post(
            "/api/v1/workspaces",
            json={"name": "Day 6 Workspace"},
            headers=owner_h,
        )
    ).json()["id"]

    for email, role in [
        ("d6_editor@example.com", "EDITOR"),
        ("d6_viewer@example.com", "VIEWER"),
    ]:
        res = await client.post(
            f"/api/v1/workspaces/{ws_id}/members",
            json={"email": email, "role": role},
            headers=owner_h,
        )
        assert res.status_code == 201

    project_id = (
        await client.post(
            f"/api/v1/workspaces/{ws_id}/projects",
            json={"name": "Day 6 Project"},
            headers=owner_h,
        )
    ).json()["id"]

    return {
        "ws_id": ws_id,
        "project_id": project_id,
        "owner": (owner_id, owner_h, owner_tokens),
        "editor": (editor_id, editor_h, editor_tokens),
        "viewer": (viewer_id, viewer_h, viewer_tokens),
    }


async def _count_project_cache_keys(
    fake_redis: InMemoryAsyncRedis, project_id: int
) -> int:
    pattern = f"{constants.REDIS_TASK_LIST_CACHE_PREFIX}:{project_id}:*"
    keys = [key async for key in fake_redis.scan_iter(match=pattern)]
    return len(keys)


@pytest.mark.asyncio
async def test_task_search_q_case_insensitive_wildcard_escape_and_total(
    client: AsyncClient,
) -> None:
    ctx = await _setup_project_env(client)
    project_id = ctx["project_id"]
    _, owner_h, _ = ctx["owner"]
    _, viewer_h, _ = ctx["viewer"]

    for title, priority in [
        ("Implement OAuth2 Login", "HIGH"),
        ("Fix oauth token refresh", "LOW"),
        ("Deploy 100% coverage", "MEDIUM"),
        ("Update API_v1 docs", "MEDIUM"),
    ]:
        res = await client.post(
            f"/api/v1/projects/{project_id}/tasks",
            json={"title": title, "priority": priority},
            headers=owner_h,
        )
        assert res.status_code == 201

    # Case-insensitive match
    res_oauth = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "OAUTH"},
        headers=viewer_h,
    )
    assert res_oauth.status_code == 200
    assert res_oauth.json()["total"] == 2

    # Combined with priority filter
    res_combo = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "oauth", "priority": "HIGH"},
        headers=viewer_h,
    )
    assert res_combo.status_code == 200
    assert res_combo.json()["total"] == 1
    assert res_combo.json()["items"][0]["title"] == "Implement OAuth2 Login"

    # Wildcard characters '%' and '_' must match literally
    res_pct = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "100%"},
        headers=viewer_h,
    )
    assert res_pct.status_code == 200
    assert res_pct.json()["total"] == 1
    assert res_pct.json()["items"][0]["title"] == "Deploy 100% coverage"

    res_under = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "API_v1"},
        headers=viewer_h,
    )
    assert res_under.status_code == 200
    assert res_under.json()["total"] == 1
    assert res_under.json()["items"][0]["title"] == "Update API_v1 docs"

    # Whitespace-only query acts as unfiltered
    res_blank = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "   "},
        headers=viewer_h,
    )
    assert res_blank.status_code == 200
    assert res_blank.json()["total"] == 4


@pytest.mark.asyncio
async def test_task_list_cache_hit_miss_and_key_isolation(
    client: AsyncClient,
    fake_redis: InMemoryAsyncRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = await _setup_project_env(client)
    project_id = ctx["project_id"]
    _, owner_h, _ = ctx["owner"]
    _, viewer_h, _ = ctx["viewer"]

    await client.post(
        f"/api/v1/projects/{project_id}/tasks",
        json={"title": "Cached Task Alpha"},
        headers=owner_h,
    )

    call_count = 0
    original_get_multi = TaskRepository.get_multi_by_project

    async def tracked_get_multi(self: TaskRepository, *args: Any, **kwargs: Any):
        nonlocal call_count
        call_count += 1
        return await original_get_multi(self, *args, **kwargs)

    monkeypatch.setattr(TaskRepository, "get_multi_by_project", tracked_get_multi)

    # First request -> cache miss -> hits DB
    res1 = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        headers=viewer_h,
    )
    assert res1.status_code == 200
    assert res1.json()["total"] == 1
    assert call_count == 1
    assert await _count_project_cache_keys(fake_redis, project_id) == 1

    # Identical second request -> cache hit -> does NOT hit DB
    res2 = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        headers=viewer_h,
    )
    assert res2.status_code == 200
    assert res2.json() == res1.json()
    assert call_count == 1

    # Different query param -> distinct cache key -> hits DB
    res3 = await client.get(
        f"/api/v1/projects/{project_id}/tasks",
        params={"q": "alpha"},
        headers=viewer_h,
    )
    assert res3.status_code == 200
    assert res3.json()["total"] == 1
    assert call_count == 2
    assert await _count_project_cache_keys(fake_redis, project_id) == 2


@pytest.mark.asyncio
async def test_task_list_cache_invalidation_across_all_mutations(
    client: AsyncClient,
    fake_redis: InMemoryAsyncRedis,
) -> None:
    ctx = await _setup_project_env(client)
    ws_id = ctx["ws_id"]
    project_id = ctx["project_id"]
    _, owner_h, _ = ctx["owner"]
    editor_id, editor_h, _ = ctx["editor"]
    _, viewer_h, _ = ctx["viewer"]

    async def warm_cache() -> dict[str, Any]:
        res = await client.get(f"/api/v1/projects/{project_id}/tasks", headers=viewer_h)
        assert res.status_code == 200
        assert await _count_project_cache_keys(fake_redis, project_id) == 1
        return res.json()

    # 1. Task create invalidates cache
    assert (await warm_cache())["total"] == 0
    task_id = (
        await client.post(
            f"/api/v1/projects/{project_id}/tasks",
            json={"title": "Initial Title", "assignee_id": editor_id},
            headers=owner_h,
        )
    ).json()["id"]
    assert await _count_project_cache_keys(fake_redis, project_id) == 0

    # 2. Task patch invalidates cache
    assert (await warm_cache())["items"][0]["title"] == "Initial Title"
    await client.patch(
        f"/api/v1/tasks/{task_id}",
        json={"title": "Updated Title"},
        headers=editor_h,
    )
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["items"][0]["title"] == "Updated Title"

    # 3. Assign & update & remove & delete label invalidate cache
    label_id = (
        await client.post(
            f"/api/v1/projects/{project_id}/labels",
            json={"name": "backend"},
            headers=owner_h,
        )
    ).json()["id"]
    await warm_cache()
    assert (
        await client.post(f"/api/v1/tasks/{task_id}/labels/{label_id}", headers=owner_h)
    ).status_code == 200
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["items"][0]["labels"][0]["name"] == "backend"

    assert (
        await client.patch(
            f"/api/v1/labels/{label_id}",
            json={"name": "api"},
            headers=owner_h,
        )
    ).status_code == 200
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["items"][0]["labels"][0]["name"] == "api"

    assert (
        await client.delete(
            f"/api/v1/tasks/{task_id}/labels/{label_id}", headers=owner_h
        )
    ).status_code == 204
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["items"][0]["labels"] == []

    assert (
        await client.delete(f"/api/v1/labels/{label_id}", headers=owner_h)
    ).status_code == 204
    assert await _count_project_cache_keys(fake_redis, project_id) == 0

    # 4. Project archive & unarchive invalidate cache
    await warm_cache()
    assert (
        await client.post(f"/api/v1/projects/{project_id}/archive", headers=owner_h)
    ).status_code == 200
    assert await _count_project_cache_keys(fake_redis, project_id) == 0

    await warm_cache()
    assert (
        await client.post(f"/api/v1/projects/{project_id}/unarchive", headers=owner_h)
    ).status_code == 200
    assert await _count_project_cache_keys(fake_redis, project_id) == 0

    # 5. Removing workspace member unassigns tasks and invalidates cache
    assert (await warm_cache())["items"][0]["assignee_id"] == editor_id
    assert (
        await client.delete(
            f"/api/v1/workspaces/{ws_id}/members/{editor_id}", headers=owner_h
        )
    ).status_code == 204
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["items"][0]["assignee_id"] is None

    # 6. Task delete invalidates cache
    assert (
        await client.delete(f"/api/v1/tasks/{task_id}", headers=owner_h)
    ).status_code == 204
    assert await _count_project_cache_keys(fake_redis, project_id) == 0
    assert (await warm_cache())["total"] == 0


@pytest.mark.asyncio
async def test_task_assignment_triggers_background_email(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = await _setup_project_env(client)
    project_id = ctx["project_id"]
    _, owner_h, _ = ctx["owner"]
    editor_id, _, _ = ctx["editor"]
    viewer_id, _, _ = ctx["viewer"]

    sent_emails: list[dict[str, Any]] = []

    async def fake_send_email(**kwargs: Any) -> None:
        sent_emails.append(kwargs)

    monkeypatch.setattr(
        task_service_module, "send_task_assigned_email", fake_send_email
    )

    # Create without assignee -> no email
    t1_res = await client.post(
        f"/api/v1/projects/{project_id}/tasks",
        json={"title": "Unassigned Task"},
        headers=owner_h,
    )
    assert t1_res.status_code == 201
    assert len(sent_emails) == 0

    # Create with assignee -> 1 email
    t2_res = await client.post(
        f"/api/v1/projects/{project_id}/tasks",
        json={"title": "Assigned Task", "assignee_id": editor_id},
        headers=owner_h,
    )
    assert t2_res.status_code == 201
    t2_id = t2_res.json()["id"]
    assert len(sent_emails) == 1
    assert sent_emails[0]["recipient_email"] == "d6_editor@example.com"
    assert sent_emails[0]["task_id"] == t2_id
    assert sent_emails[0]["assigned_by"] == "Owner Six"

    # Patch title only or same assignee -> no duplicate email
    assert (
        await client.patch(
            f"/api/v1/tasks/{t2_id}",
            json={"title": "Renamed Assigned Task", "assignee_id": editor_id},
            headers=owner_h,
        )
    ).status_code == 200
    assert len(sent_emails) == 1

    # Patch to a new assignee -> sends email to new assignee
    assert (
        await client.patch(
            f"/api/v1/tasks/{t2_id}",
            json={"assignee_id": viewer_id},
            headers=owner_h,
        )
    ).status_code == 200
    assert len(sent_emails) == 2
    assert sent_emails[1]["recipient_email"] == "d6_viewer@example.com"

    # Unassign (assignee_id = None) -> no email
    assert (
        await client.patch(
            f"/api/v1/tasks/{t2_id}",
            json={"assignee_id": None},
            headers=owner_h,
        )
    ).status_code == 200
    assert len(sent_emails) == 2


@pytest.mark.asyncio
async def test_auth_logout_revokes_access_and_refresh_tokens(
    client: AsyncClient,
) -> None:
    _, alice_h, alice_tokens = await _register_and_login(
        client, "logout_alice@example.com", "Logout Alice"
    )
    _, _, bob_tokens = await _register_and_login(
        client, "logout_bob@example.com", "Logout Bob"
    )

    # Passing another user's refresh token returns 401 and keeps Alice's token valid
    bad_logout = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": bob_tokens["refresh_token"]},
        headers=alice_h,
    )
    assert bad_logout.status_code == 401
    assert (await client.get("/api/v1/users/me", headers=alice_h)).status_code == 200

    # Logout with both access & refresh token
    ok_logout = await client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": alice_tokens["refresh_token"]},
        headers=alice_h,
    )
    assert ok_logout.status_code == 204

    # Access token is now rejected with 401 + WWW-Authenticate
    me_after = await client.get("/api/v1/users/me", headers=alice_h)
    assert me_after.status_code == 401
    assert me_after.headers.get("www-authenticate") == "Bearer"

    # Refresh token is also rejected with 401
    refresh_after = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": alice_tokens["refresh_token"]},
    )
    assert refresh_after.status_code == 401

    # Logout without body revokes access token cleanly
    _, bob_h, _ = await _register_and_login(
        client, "logout_carol@example.com", "Logout Carol"
    )
    assert (await client.post("/api/v1/auth/logout", headers=bob_h)).status_code == 204
    assert (await client.get("/api/v1/users/me", headers=bob_h)).status_code == 401


@pytest.mark.asyncio
async def test_refresh_token_rotation_revokes_old_refresh_token(
    client: AsyncClient,
) -> None:
    _, _, initial_tokens = await _register_and_login(
        client, "rotate@example.com", "Rotate User"
    )

    # First refresh succeeds and issues new token pair
    first_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": initial_tokens["refresh_token"]},
    )
    assert first_refresh.status_code == 200
    rotated_tokens = first_refresh.json()
    assert rotated_tokens["refresh_token"] != initial_tokens["refresh_token"]

    # Reusing the old refresh token fails with 401
    replay = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": initial_tokens["refresh_token"]},
    )
    assert replay.status_code == 401

    # New refresh token works
    second_refresh = await client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": rotated_tokens["refresh_token"]},
    )
    assert second_refresh.status_code == 200


@pytest.mark.asyncio
async def test_change_password_invalidates_old_tokens_but_allows_new_login(
    client: AsyncClient,
) -> None:
    _, old_headers, old_tokens = await _register_and_login(
        client,
        "pwchange@example.com",
        "PW Change User",
        password="oldpassword123",
    )

    # Change password
    res = await client.post(
        "/api/v1/users/me/change-password",
        json={
            "current_password": "oldpassword123",
            "new_password": "newpassword456",
        },
        headers=old_headers,
    )
    assert res.status_code == 204

    # Old access token and old refresh token are both rejected
    assert (
        await client.get("/api/v1/users/me", headers=old_headers)
    ).status_code == 401
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": old_tokens["refresh_token"]},
        )
    ).status_code == 401

    # Immediate re-login with new password produces valid usable tokens
    relogin = await client.post(
        "/api/v1/auth/login",
        json={"email": "pwchange@example.com", "password": "newpassword456"},
    )
    assert relogin.status_code == 200
    new_tokens = relogin.json()
    new_headers = {"Authorization": f"Bearer {new_tokens['access_token']}"}
    assert (
        await client.get("/api/v1/users/me", headers=new_headers)
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/auth/refresh",
            json={"refresh_token": new_tokens["refresh_token"]},
        )
    ).status_code == 200
