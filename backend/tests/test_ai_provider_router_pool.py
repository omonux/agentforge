import asyncio

import httpx

from app import ai_provider_router


def test_provider_http_client_is_reused_and_closed():
    async def scenario():
        first = await ai_provider_router._get_client()
        second = await ai_provider_router._get_client()
        assert first is second
        await ai_provider_router.close_client()
        assert first.is_closed
        third = await ai_provider_router._get_client()
        assert third is not first
        await ai_provider_router.close_client()

    asyncio.run(scenario())


def test_provider_request_uses_shared_client_and_request_timeout(monkeypatch):
    calls = []

    class FakeClient:
        async def post(self, url, **kwargs):
            calls.append((url, kwargs))
            request = httpx.Request("POST", url)
            return httpx.Response(
                200,
                request=request,
                json={"choices": [{"message": {"content": "  Fast answer  "}}]},
            )

    async def fake_get_client():
        return FakeClient()

    monkeypatch.setattr(ai_provider_router, "_get_client", fake_get_client)
    provider = ai_provider_router.Provider(
        "Test", "https://provider.example/v1", "not-a-real-key", "test-model"
    )

    answer = asyncio.run(
        ai_provider_router._request(
            provider, [{"role": "user", "content": "hello"}], 0.2, 7.5
        )
    )

    assert answer == "Fast answer"
    assert calls[0][0] == "https://provider.example/v1/chat/completions"
    assert calls[0][1]["timeout"] == 7.5
