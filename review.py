"""One explicit, tool-free vision pass over the returned bytes."""

from __future__ import annotations

import asyncio
import copy
import json
import re

from .settings import REVIEW, Problem


def visual_parts(payload):
    parts = []
    for message in payload.get("input", payload.get("messages", [])):
        if message.get("role") != "user":
            continue
        for part in message.get("content") or []:
            if isinstance(part, dict) and part.get("type") in (
                "input_image",
                "image_url",
            ):
                image = part.get("image_url")
                url = image.get("url") if isinstance(image, dict) else image
                if (
                    isinstance(url, str)
                    and url.startswith("data:image/")
                    and ";base64," in url
                ):
                    parts.append(url)
    return parts


def unpack(text, files):
    text = text.strip()
    if not text:
        raise Problem("看图模型没有返回有效内容。")
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        obj = json.loads(raw)
    except ValueError:
        if raw.startswith(("{", "[{")):
            raise Problem("看图结果不完整，请补看。")
        return text
    if (
        not isinstance(obj, dict)
        or obj.get("unseen")
        or not isinstance(obj.get("reply"), str)
    ):
        raise Problem("看图模型的回复格式不完整。")
    captions = obj.get("captions")
    if isinstance(captions, list) and len(captions) == len(files):
        for item, caption in zip(files, captions):
            if isinstance(caption, str):
                item["caption"] = " ".join(caption.split())[:200]
    return obj["reply"]


async def review(provider, persona, job, paths, guide):
    if (
        not provider
        or not hasattr(provider, "_prepare_chat_payload")
        or not hasattr(provider, "_query")
    ):
        raise Problem("看图需要支持图片的 OpenAI 兼容对话提供商。")
    # The usual text_chat retry path can remove rejected pictures and return
    # plausible prose. Never mark such an answer as a successful visual review.
    prov = copy.copy(provider)
    config = prov.provider_config
    extra = config.get("custom_extra_body")
    safe = {
        k: v
        for k, v in (extra or {}).items()
        if k
        not in (
            "tools",
            "tool_choice",
            "input",
            "messages",
            "functions",
            "function_call",
            "stream",
            "model",
        )
    }
    prov.provider_config = {**config, "custom_extra_body": safe}
    if getattr(prov, "client", None) and hasattr(prov.client, "with_options"):
        prov.client = prov.client.with_options(max_retries=0)
    details = {
        "用户原话": job["request"],
        "实际成图数": len(paths),
        "缺少的版本": job.get("missing", []),
    }
    if job.get("resume_from"):
        details["本次接着画的要求（以成图为准）"] = list(dict.fromkeys(job["prompts"]))
    prompt = json.dumps(details, ensure_ascii=False)
    system = (
        persona
        + "\n"
        + (guide or REVIEW)
        + '\n仅返回 JSON 对象 {"reply":"发给对方的回复","captions":["按附件顺序，每张一句简短画面事实"]}。'
        '看不到图片时返回 {"unseen":true}。'
    )
    for i, item in enumerate(job["files"], 1):
        if item.get("frames", 1) > 1:
            system += f" 图{i}为一张动图，预览按从左到右、从上到下的时间顺序排列，共{item['frames']}帧。"
    async with asyncio.timeout(120):
        payload, _ = await prov._prepare_chat_payload(
            prompt=prompt, image_urls=paths, system_prompt=system
        )
        if not paths or len(visual_parts(payload)) != len(paths):
            raise Problem("附图没有完整进入看图请求。")
        answer = await prov._query(payload, None, request_max_retries=1)
    if answer.role != "assistant":
        raise Problem("看图模型未能作答。")
    return unpack(answer.completion_text or "", job["files"])
