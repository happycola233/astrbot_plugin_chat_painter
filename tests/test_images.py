"""Run with a mock transport. Nothing is sent to a live model."""

import base64
import io
import json
from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest
from astrbot_plugin_chat_painter.images import decode, inspect_image, request_one
from astrbot_plugin_chat_painter.review import review
from astrbot_plugin_chat_painter.settings import (
    Connection,
    Problem,
    connection,
    options,
    positive,
    prompts,
)
from PIL import Image


def picture(color="blue"):
    b = io.BytesIO()
    Image.new("RGB", (8, 10), color).save(b, "PNG")
    return b.getvalue()


CHANNEL = Connection("https://image.example/v1", "fixture")
PARAMS = {"model": "fake"}


@pytest.mark.asyncio
@pytest.mark.parametrize("no_store", [False, True])
async def test_endpoints_and_byte_exact_parent(no_store):
    original = picture("red")
    seen = []

    async def handle(req):
        seen.append(req.url.path)
        assert req.headers["authorization"] == "Bearer fixture"
        if req.url.path.endswith("edits"):
            assert "multipart/form-data" in req.headers["content-type"]
            assert original in req.content and b'name="image"' in req.content
            assert b'name="n"' in req.content
            assert (b'name="store"' in req.content) == no_store
        else:
            assert json.loads(req.content) == {
                "prompt": "  文字\n原样  ",
                "n": 1,
                "model": "fake",
            }
        return httpx.Response(
            200,
            json={
                "data": [{"b64_json": base64.b64encode(picture()).decode()}],
                "model": "alias",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        result, meta = await request_one(client, CHANNEL, PARAMS, "  文字\n原样  ", [])
        assert result == picture() and meta["reported_model"] == "alias"
        edit_params = {**PARAMS, "store": False} if no_store else PARAMS
        await request_one(
            client, CHANNEL, edit_params, "换颜色", [inspect_image(original)]
        )
    assert seen == ["/v1/images/generations", "/v1/images/edits"]


@pytest.mark.asyncio
async def test_result_host_without_key_or_cookies():
    seen = []

    async def handle(req):
        seen.append(req.url.host)
        if req.method == "POST":
            return httpx.Response(
                200, json={"data": [{"url": "https://assets.example/a"}]}
            )
        assert "authorization" not in req.headers and "cookie" not in req.headers
        return httpx.Response(200, content=picture())

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), cookies={"a": "x"}
    ) as client:
        with pytest.raises(Problem):
            await request_one(client, CHANNEL, PARAMS, "a", [])
        data, _ = await request_one(
            client, CHANNEL, PARAMS, "a", [], ["assets.example"]
        )
    assert (
        seen == ["image.example", "image.example", "assets.example"]
        and data == picture()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 429, 503, 302, 200])
async def test_no_regeneration_after_failure(status):
    calls = []

    def handle(req):
        calls.append(req.url)
        return httpx.Response(
            status, headers={"Location": "https://elsewhere.example"}, json={"data": []}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(Problem):
            await request_one(client, CHANNEL, PARAMS, "a", [])
    assert len(calls) == 1


def test_standalone_connection_requires_pair():
    source = SimpleNamespace(
        provider_config={"api_base": "https://old.example/v1"},
        get_current_key=lambda: "old",
    )
    assert connection({}, source).key == "old"
    with pytest.raises(Problem):
        connection({"api_base": "https://new.example/v1"}, source)
    with pytest.raises(Problem):
        connection({"api_key": "new"}, source)
    assert "fixture" not in repr(CHANNEL)
    with pytest.raises(Problem):
        decode("not base64")
    with pytest.raises(Problem):
        inspect_image(b"not an image")


def test_requested_options_and_different_prompts():
    cfg = {"model": "demo", "sizes": ["1024x1536"], "qualities": ["low"]}
    assert options(cfg, "2:3") == {"model": "demo", "size": "1024x1536"}
    with pytest.raises(Problem):
        options(cfg, "1:1")
    with pytest.raises(Problem):
        options(cfg, "auto")
    with pytest.raises(Problem):
        options(cfg, "", "high")
    assert prompts("default", 2, "A|||B", "", False) == ["A", "B"]
    assert prompts("rewritten", 1, "", "保持\n原文", True) == ["保持\n原文"]
    with pytest.raises(Problem):
        prompts("a", 2, "abc", "", False)
    for n in (0, 4, -1, 1.5, True, None):
        with pytest.raises(Problem):
            positive(n, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("responses", [True, False])
async def test_visual_review_checks_each_photo_and_never_draws(responses):
    file_count = 2

    class Provider:
        provider_config: ClassVar = {
            "custom_extra_body": {
                "tools": [{"type": "image_generation"}],
                "reasoning_effort": "low",
            }
        }

        async def _prepare_chat_payload(self, **kwargs):
            part = (
                {"type": "input_image", "image_url": "data:image/png;base64,QQ=="}
                if responses
                else {
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64,QQ=="},
                }
            )
            return {
                "input" if responses else "messages": [
                    {"role": "user", "content": [part] * file_count}
                ]
            }, None

        async def _query(self, payload, tools, **kw):
            assert (
                tools is None
                and "tools" not in self.provider_config["custom_extra_body"]
            )
            assert kw["request_max_retries"] == 1
            return SimpleNamespace(
                role="assistant",
                completion_text='{"reply":"[图2][图1]","captions":["猫","兔"]}',
            )

    task = {"request": "画两张", "files": [{}, {}]}
    provider = Provider()
    assert await review(provider, "", task, ["a", "b"], "") == "[图2][图1]"
    assert "tools" in provider.provider_config["custom_extra_body"]
    assert task["files"][1]["caption"] == "兔"
    file_count = 1
    with pytest.raises(Problem, match="附图"):
        await review(provider, "", task, ["a", "b"], "")
