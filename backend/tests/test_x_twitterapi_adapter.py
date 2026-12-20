from types import SimpleNamespace

import pytest

from app.services.scraping.adapters.x_twitterapi_adapter import (
    TwitterApiCreditsExhausted,
    XTwitterApiAdapter,
)


@pytest.mark.asyncio
async def test_credit_exhaustion_stops_remaining_accounts(monkeypatch):
    source = SimpleNamespace(
        platform="x",
        fetch_config={"min_interval_sec": 0, "concurrency": 1},
        auth_status="ok",
    )
    accounts = [
        SimpleNamespace(handle=f"account_{index}", id=index)
        for index in range(5)
    ]
    adapter = XTwitterApiAdapter()
    calls = []

    async def no_sleep(_delay):
        return None

    async def credits_exhausted(*args, **kwargs):
        calls.append(args[2])
        raise TwitterApiCreditsExhausted("credits is not enough")

    monkeypatch.setenv("TWITTERAPI_IO_KEY", "test-key")
    monkeypatch.setattr("asyncio.sleep", no_sleep)
    monkeypatch.setattr(adapter, "_user_tweets", credits_exhausted)

    with pytest.raises(TwitterApiCreditsExhausted):
        await adapter.fetch(source, accounts=accounts)

    assert calls == ["account_0"]
    assert source.auth_status == "expired"


@pytest.mark.asyncio
async def test_selected_reader_requires_its_own_key(monkeypatch):
    monkeypatch.setenv("X_READ_PROVIDER", "blipbird")
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "legacy")
    monkeypatch.delenv("BLIPBIRD_API_KEY", raising=False)
    adapter = XTwitterApiAdapter()
    health = await adapter.health_check()
    assert not health.ok and "BLIPBIRD_API_KEY" in health.reason
    assert await adapter.fetch(SimpleNamespace(platform="x")) == []
    monkeypatch.setenv("X_READ_PROVIDER", "unknown")
    assert not (await adapter.health_check()).ok


@pytest.mark.asyncio
async def test_timeline_and_search_keep_source_attribution(monkeypatch):
    import httpx

    monkeypatch.setenv("X_READ_PROVIDER", "blipbird")
    monkeypatch.setenv("TWITTERAPI_IO_KEY", "legacy")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "reader")
    seen = []
    post = {"id": "42", "text": "完整原文", "url": "https://x.com/demo/status/42"}

    async def send(client, request, **kwargs):
        seen.append((request, client.follow_redirects))
        if request.url.path == "/twitter/user/last_tweets":
            return httpx.Response(200, json={"data": {"tweets": [post]}})
        return httpx.Response(200, json={"tweets": [dict(post, isReply=True), post]})

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    adapter = XTwitterApiAdapter()
    source = SimpleNamespace(platform="x", fetch_config={"min_interval_sec": 0})
    account = SimpleNamespace(handle="@demo", id=7)
    timeline = await adapter.fetch(source, accounts=[account])
    assert len(timeline) == 1 and timeline[0].source_account_id == 7
    source.fetch_config["keywords"] = ["项目"]
    found = await adapter.fetch(source)
    assert len(found) == 1 and found[0].content == "完整原文"
    assert found[0].extras["discovered_from"] == "search:项目"
    assert [r.url.path for r, _ in seen] == ["/twitter/user/last_tweets", "/twitter/tweet/advanced_search"]
    assert seen[0][0].url.params["userName"] == "demo"
    assert seen[1][0].url.params["queryType"] == "Latest"
    for request, redirects in seen:
        assert request.url.host == "api.blipbird.com"
        assert request.headers["x-api-key"] == "reader"
        assert not redirects


@pytest.mark.asyncio
async def test_reader_402_stops_next_keyword(monkeypatch):
    import httpx

    monkeypatch.setenv("X_READ_PROVIDER", "blipbird")
    monkeypatch.setenv("BLIPBIRD_API_KEY", "reader")
    queries = []

    async def exhausted(client, request, **kwargs):
        queries.append(request.url.params["query"])
        return httpx.Response(402, text="insufficient credits")

    monkeypatch.setattr(httpx.AsyncClient, "send", exhausted)
    source = SimpleNamespace(platform="x", fetch_config={
        "keywords": ["first", "second"], "min_interval_sec": 0, "concurrency": 1,
    })
    with pytest.raises(TwitterApiCreditsExhausted):
        await XTwitterApiAdapter().fetch(source)
    assert queries == ["first"]
    assert source.auth_status == "expired"
