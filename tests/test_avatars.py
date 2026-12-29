"""Reference order and privacy with an in-memory image API."""

import base64
from email import policy
from email.parser import BytesParser

import httpx
import pytest
from astrbot_plugin_chat_painter.images import inspect_image, request_one
from astrbot_plugin_chat_painter.references import avatar_selectors
from astrbot_plugin_chat_painter.settings import Problem
from test_images import CHANNEL, PARAMS, picture


def test_portrait_order_and_mixed_inputs():
    assert avatar_selectors("本人， @2、@1", 0) == ["本人", "@2", "@1"]
    assert avatar_selectors("星屿, 鹿鸣", 1) == ["星屿", "鹿鸣"]


@pytest.mark.parametrize(
    ("value", "n"),
    [("本人,@1", 2), ("，", 0), (["本人"], 0), ("本人", 3), ("a,b,c,d", 0)],
)
def test_validate_before_download(value, n):
    with pytest.raises(Problem):
        avatar_selectors(value, n)


@pytest.mark.asyncio
async def test_original_and_portraits_in_exact_order():
    expected = [picture(c) for c in ("blue", "green", "orange")]

    async def handle(req):
        assert req.url.path == "/v1/images/edits"
        body = BytesParser(policy=policy.default).parsebytes(
            b"Content-Type: "
            + req.headers["content-type"].encode()
            + b"\r\n\r\n"
            + req.content
        )
        parts = [p for p in body.iter_parts() if p.get_filename()]
        assert [p.get_param("name", header="content-disposition") for p in parts] == [
            "image[]"
        ] * 3
        assert [p.get_filename() for p in parts] == ["ref1.png", "ref2.png", "ref3.png"]
        assert [p.get_payload(decode=True) for p in parts] == expected
        return httpx.Response(
            200, json={"data": [{"b64_json": base64.b64encode(picture()).decode()}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        await request_one(
            client,
            CHANNEL,
            PARAMS,
            "图二、图三在图一里合影",
            [inspect_image(b) for b in expected],
        )
