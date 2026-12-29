"""Images API transport. No implicit fallback, SDK retries or redirect credentials."""

from __future__ import annotations

import base64
import binascii
import io
import json
import math
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

from .settings import MAX_PIXELS, Connection, Problem

MAX_FILE = 40 * 1024 * 1024
MAX_JSON = 56 * 1024 * 1024
FORMATS = {"PNG": "png", "JPEG": "jpeg", "WEBP": "webp", "GIF": "gif"}


@dataclass(frozen=True)
class Asset:
    data: bytes
    ext: str
    width: int
    height: int
    frames: int = 1


def decode(text):
    if not isinstance(text, str) or len(text) > MAX_JSON:
        raise Problem("图像数据缺失或太大。")
    if text.startswith("data:image/"):
        text = text.partition(",")[2]
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise Problem("图像编码无效。") from exc


def inspect_image(data):
    if not data or len(data) > MAX_FILE:
        raise Problem("图片为空或超过 40 MB。")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in FORMATS or im.width * im.height > MAX_PIXELS:
                raise Problem("只支持 2400 万像素以内的 PNG、JPEG、WebP 或 GIF。")
            frames = getattr(im, "n_frames", 1)
            if frames > 16 or frames * im.width * im.height > 64_000_000:
                raise Problem("动图超过 16 帧或总像素过多。")
            result = Asset(data, FORMATS[im.format], im.width, im.height, frames)
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
        return result
    except (
        UnidentifiedImageError,
        OSError,
        Image.DecompressionBombError,
        SyntaxError,
    ) as exc:
        raise Problem("无法读取返回的图片。") from exc


def visual_copy(data):
    with Image.open(io.BytesIO(data)) as im:
        frames = getattr(im, "n_frames", 1)
        # Keep the original for delivery. A single visual input shows the motion in order.
        if frames > 1:
            side = math.ceil(math.sqrt(frames))
            rgb = Image.new(
                "RGB", (side * 384, math.ceil(frames / side) * 384), "white"
            )
            for n in range(frames):
                im.seek(n)
                layer = im.convert("RGBA")
                layer.thumbnail((384, 384), Image.Resampling.LANCZOS)
                rgb.paste(
                    layer,
                    ((n % side) * 384, (n // side) * 384),
                    mask=layer.getchannel("A"),
                )
        else:
            im.thumbnail((2048, 2048), Image.Resampling.LANCZOS)
            layer = im.convert("RGBA")
            rgb = Image.new("RGB", im.size, "white")
            rgb.paste(layer, mask=layer.getchannel("A"))
        for q in (88, 76, 60, 45):
            buf = io.BytesIO()
            rgb.save(buf, "JPEG", quality=q)
            if buf.tell() <= 1024 * 1024:
                break
        return buf.getvalue()


async def read(response, limit):
    if response.status_code // 100 != 2:
        raise Problem(f"上游返回 HTTP {response.status_code}，未重试。")
    data = bytearray()
    async for chunk in response.aiter_bytes():
        data.extend(chunk)
        if len(data) > limit:
            raise Problem("上游响应太大，已停止接收。")
    return bytes(data)


def validate_mask(original, mask):
    if mask.ext != "png" or (original.width, original.height) != (
        mask.width,
        mask.height,
    ):
        raise Problem("蒙版须为 PNG，且与第一张原图宽高一致。")
    with Image.open(io.BytesIO(mask.data)) as im:
        if im.convert("RGBA").getchannel("A").getextrema()[0] != 0:
            raise Problem("蒙版中需要完全透明的区域来指定编辑位置。")


async def event_lines(response):
    # Enforce a limit before constructing an entire Base64 SSE line.
    buf = bytearray()
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > 5 * MAX_JSON:
            raise Problem("流式图片响应过大。")
        pieces = chunk.split(b"\n")
        for i, piece in enumerate(pieces):
            if len(buf) + len(piece) > MAX_JSON:
                raise Problem("单个图片事件过大。")
            buf.extend(piece)
            if i < len(pieces) - 1:
                yield bytes(buf).rstrip(b"\r")
                buf.clear()
    if buf:
        yield bytes(buf).rstrip(b"\r")
    yield b""


async def streamed(response, on_preview):
    """Only a completed event is a billable result to deliver, never a draft."""
    parts = []
    kind = ""
    progress = 0
    length = 0
    async for line in event_lines(response):
        if line.startswith(b"event:"):
            kind = line[6:].strip().decode("ascii", errors="ignore")
        elif line.startswith(b"data:"):
            length += len(line)
            if length > MAX_JSON:
                raise Problem("图片事件过大。")
            parts.append(line[5:].lstrip())
        elif not line and parts:
            payload = b"\n".join(parts)
            parts = []
            length = 0
            if payload.strip() == b"[DONE]":
                break
            try:
                event = json.loads(payload)
            except (ValueError, UnicodeError) as exc:
                raise Problem("无法解析图片事件。") from exc
            if not isinstance(event, dict):
                raise Problem("上游返回了无法识别的图片事件。")
            name = event.get("type") or kind
            kind = ""
            if name in ("image_generation.completed", "image_edit.completed"):
                return {**event, "data": [event]}
            if name in ("image_generation.partial_image", "image_edit.partial_image"):
                if progress < 3 and on_preview and event.get("b64_json"):
                    progress += 1
                    try:
                        await on_preview(decode(event["b64_json"]))
                    except (Problem, OSError):
                        pass  # A malformed draft cannot invalidate the finished image.
            elif event.get("error") or name in (
                "error",
                "image_generation.failed",
                "image_edit.failed",
            ):
                raise Problem("上游在流式绘图过程中报告失败，未重试。")
    raise Problem("流式连接结束时没有完整成图，请核对上游。")


async def request_one(
    client: httpx.AsyncClient,
    target: Connection,
    params: dict,
    prompt: str,
    refs: list[Asset],
    hosts=(),
    *,
    mask=None,
    on_preview=None,
):
    payload = {**params, "prompt": prompt, "n": 1}
    if refs:
        payload = {
            k: str(v).lower() if isinstance(v, bool) else str(v)
            for k, v in payload.items()
        }
        name = "image" if len(refs) == 1 else "image[]"
        files = [
            (name, (f"ref{i}.{a.ext}", a.data, f"image/{a.ext}"))
            for i, a in enumerate(refs, 1)
        ]
        if mask:
            files.append(("mask", ("mask.png", mask.data, "image/png")))
        route, kwargs = "edits", {"data": payload, "files": files}
    else:
        route, kwargs = "generations", {"json": payload}
    headers = {"Authorization": "Bearer " + target.key}
    async with client.stream(
        "POST",
        f"{target.base}/images/{route}",
        headers=headers,
        follow_redirects=False,
        **kwargs,
    ) as resp:
        if resp.status_code // 100 != 2:
            raise Problem(
                f"上游返回 HTTP {resp.status_code}，请核对渠道和请求参数。未重试。"
            )
        if "text/event-stream" in resp.headers.get("content-type", "").lower():
            result = await streamed(resp, on_preview)
        else:
            try:
                result = json.loads(await read(resp, MAX_JSON))
            except (ValueError, UnicodeError) as exc:
                raise Problem("上游没有返回可用的图片数据。") from exc
    try:
        rows = result["data"]
        if (
            not isinstance(rows, list)
            or len(rows) != 1
            or not isinstance(rows[0], dict)
        ):
            raise Problem("单张请求没有恰好返回一张图，请检查渠道记录。")
        row = rows[0]
    except (KeyError, TypeError, json.JSONDecodeError, UnicodeError) as exc:
        raise Problem("上游没有返回可用的图片列表。") from exc
    if row.get("b64_json"):
        data = decode(row["b64_json"])
    elif row.get("url"):
        # A relay may answer with a signed URL. No cookies or API key on download.
        url = httpx.URL(row["url"])
        if (
            url.scheme != "https"
            or url.userinfo
            or url.port not in (443, None)
            or url.host not in {urlsplit(target.base).hostname, *hosts}
        ):
            raise Problem("返回了未授权的图片下载域名，请检查渠道设置。")
        req = httpx.Request("GET", url)
        resp = await client.send(req, stream=True, follow_redirects=False, auth=None)
        try:
            data = await read(resp, MAX_FILE)
        finally:
            await resp.aclose()
    else:
        raise Problem("没有收到图片，未自动补画。")
    return data, {
        "reported_format": str(
            row.get("output_format") or result.get("output_format") or ""
        )[:40],
        "reported_background": str(
            row.get("background") or result.get("background") or ""
        )[:40],
        "reported_model": str(result.get("model") or "")[:120],
        "revised": str(row.get("revised_prompt") or "")[:16000],
        "reported_quality": str(row.get("quality") or result.get("quality") or "")[:40],
        "reported_complexity": str(
            row.get("complexity") or result.get("complexity") or ""
        )[:40],
    }
