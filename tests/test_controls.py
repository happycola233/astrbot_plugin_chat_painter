"""Request boundaries and transport tests, no network or real images."""

import base64
import io
import json
from pathlib import Path

import httpx
import pytest
from astrbot_plugin_chat_painter.images import (
    Connection,
    inspect_image,
    request_one,
    validate_mask,
)
from astrbot_plugin_chat_painter.ledger import check
from astrbot_plugin_chat_painter.settings import Problem, options
from PIL import Image


@pytest.fixture
def cfg():
    schema = json.loads(
        (Path(__file__).parents[1] / "_conf_schema.json").read_text("utf8")
    )
    return {k: spec["default"] for k, spec in schema.items()}


@pytest.mark.parametrize("mode", ["images", "responses"])
@pytest.mark.parametrize("editing", [True, False])
def test_moderation_is_admin_only(cfg, mode, editing):
    cfg.update(mode=mode)
    assert options(cfg, editing=editing)["moderation"] == "low"
    cfg["moderation"] = ""
    assert "moderation" not in options(cfg, editing=editing)
    cfg["moderation"] = "auto"
    assert options(cfg, editing=editing)["moderation"] == "auto"
    with pytest.raises(TypeError):
        options(cfg, moderation="low")
    with pytest.raises(Problem):
        options({**cfg, "moderation": "invalid"})


def test_route_filter(cfg):
    cfg.update(
        input_fidelity="high",
        action="generate",
        output_format="webp",
        output_compression="0",
        background="transparent",
        complexity="medium",
        response_format="b64_json",
        edit_no_store=True,
        stream="true",
        partial_images="2",
    )
    common = {
        "quality": "high",
        "size": "1024x1024",
        "moderation": "low",
        "background": "transparent",
        "complexity": "medium",
        "output_format": "webp",
        "output_compression": 0,
    }
    assert options(cfg, editing=False) == dict(
        common, stream=True, partial_images=2, response_format="b64_json"
    )
    assert options(cfg, editing=True) == dict(
        common, stream=True, partial_images=2, store=False, input_fidelity="high"
    )
    cfg.update(mode="responses")
    assert options(cfg, editing=False) == dict(common, action="generate")
    cfg.update(action="edit")
    assert options(cfg, editing=True) == dict(
        common, action="edit", input_fidelity="high"
    )
    with pytest.raises(Problem):
        options(cfg, editing=False)


def test_format_policy(cfg):
    cfg.update(output_format="jpeg", output_compression="88")
    assert options(cfg)["output_compression"] == 88
    out = options(cfg, background="transparent")
    assert out["output_format"] == "png" and "output_compression" not in out
    with pytest.raises(Problem):
        options(cfg, background="transparent", output_format="jpeg")
    with pytest.raises(Problem):
        options(cfg, output_format="gif")
    cfg.update(formats=[], backgrounds=[])
    for args in ({"background": "transparent"}, {"output_format": "webp"}):
        with pytest.raises(Problem):
            options(cfg, **args)
    with pytest.raises(Problem):
        options({**cfg, "output_compression": "110"})


def test_gif_only(cfg):
    cfg.update(
        frame_count="4",
        frame_duration_ms="200",
        output_compression="70",
        formats=["png", "gif"],
    )
    assert "frame_count" not in options(cfg)
    params = options(cfg, output_format="gif")
    assert params["frame_count"] == 4 and params["frame_duration_ms"] == 200
    assert "output_compression" not in params
    for patch in (
        {"stream": "true"},
        {"frame_count": "17"},
        {"frame_duration_ms": "10"},
    ):
        with pytest.raises(Problem):
            options({**cfg, **patch}, output_format="gif")


def image_bytes(fmt="PNG", color="blue"):
    out = io.BytesIO()
    image = Image.new("RGBA", (32, 32), color)
    if fmt == "JPEG":
        image = image.convert("RGB")
    kwargs = (
        {"save_all": True, "append_images": [Image.new("RGB", (32, 32), "red")]}
        if fmt == "GIF"
        else {}
    )
    image.save(out, fmt, **kwargs)
    return out.getvalue()


@pytest.mark.parametrize("fmt", ["WEBP", "PNG", "GIF", "JPEG"])
def test_originals(fmt):
    data = image_bytes(fmt)
    info, small = check(data)
    assert info["ext"] == fmt.lower()
    assert info["frames"] == (2 if fmt == "GIF" else 1)
    assert inspect_image(data).data == data
    assert inspect_image(small).ext == "jpeg"


@pytest.mark.asyncio
async def test_stream_and_mask(cfg):
    src = inspect_image(image_bytes())
    mask = inspect_image(image_bytes(color=(0, 0, 0, 0)))
    validate_mask(src, mask)
    with pytest.raises(Problem):
        validate_mask(src, src)
    cfg.update(stream="true", partial_images="1", edit_no_store=True)
    result = image_bytes("WEBP")
    previews = []

    async def preview(data):
        previews.append(data)

    def handle(req):
        content = req.content
        assert (
            b'name="mask"' in content and mask.data in content and src.data in content
        )
        assert b'name="store"\r\n\r\nfalse' in content
        assert b'name="stream"\r\n\r\ntrue' in content
        assert b'name="moderation"\r\n\r\nlow' in content
        events = []
        for kind, data in (("partial_image", src.data), ("completed", result)):
            record = {
                "type": "image_edit." + kind,
                "b64_json": base64.b64encode(data).decode(),
            }
            events.append("data: " + json.dumps(record) + "\r\n\r\n")
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, content="".join(events)
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        raw, _ = await request_one(
            client,
            Connection("https://mock.invalid/v1", "fake"),
            options(cfg, editing=True),
            "test",
            [src],
            mask=mask,
            on_preview=preview,
        )
    assert previews == [src.data] and raw == result


@pytest.mark.asyncio
async def test_stream_without_final(cfg):
    calls = []

    def handle(req):
        calls.append(req)
        assert json.loads(req.content)["stream"] is True
        return httpx.Response(
            200,
            headers={"Content-Type": "text/event-stream"},
            content='data: {"type":"image_generation.partial_image"}\n\ndata: [DONE]\n\n',
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(Problem):
            await request_one(
                client,
                Connection("https://mock.invalid/v1", "fake"),
                options({**cfg, "stream": "true"}),
                "test",
                [],
            )
    assert len(calls) == 1
