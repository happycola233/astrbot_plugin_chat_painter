"""Dashboard bridge. Never send a saved API key back to the page."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from pathlib import Path

from astrbot.api.web import error_response, json_response, request

from .ledger import HELD, LABELS
from .settings import (
    INSTRUCTIONS,
    REVIEW,
    Problem,
    connection,
    options,
    positive,
)

SCHEMA = json.loads(
    Path(__file__).with_name("_conf_schema.json").read_text(encoding="utf-8")
)


def configured(config, payload):
    result = {k: config.get(k, spec["default"]) for k, spec in SCHEMA.items()}
    if not isinstance(payload, dict):
        raise Problem("没有收到设置。")
    for k, v in payload.items():
        if k not in SCHEMA:
            continue
        if type(v) is not type(SCHEMA[k]["default"]):
            raise Problem("请检查设置内容。")
        if isinstance(v, str):
            v = v.strip()
            if len(v) > 4000:
                raise Problem("设置内容过长。")
        elif isinstance(v, list):
            if len(v) > 2000 or any(not isinstance(s, str) or len(s) > 255 for s in v):
                raise Problem("列表格式不正确。")
            v = list(dict.fromkeys(s.strip() for s in v if s.strip()))
        result[k] = v
    if (
        result["api_key"]
        and result["api_base"] != config.get("api_base", "")
        and result["api_key"] == config.get("api_key")
    ):
        raise Problem(
            "更换独立 API Base 时请同时更新独立 API Key，避免把旧密钥交给新渠道。"
        )
    if result["api_base"] or result["api_key"]:
        connection(result)
    if result["mode"] not in ("images", "responses"):
        raise Problem("请选择生图方式。")
    if (
        result["enabled"]
        and result["mode"] == "images"
        and not result["provider"]
        and not result["api_base"]
    ):
        raise Problem("请选择提供商，或填写独立地址和密钥。")
    if any(not s.isdecimal() for s in result["groups"]) or any(
        s != "*" and not s.isdecimal() for s in result["users"]
    ):
        raise Problem("群号和 QQ 号应为数字。")
    if any(not re.fullmatch(r"[A-Za-z0-9.-]+", s) for s in result["download_hosts"]):
        raise Problem("下载域名不能包含路径或通配符。")
    positive(result["max_count"], 3)
    if positive(result["timeout"], 1800) < 30:
        raise Problem("每张图片的等待时间请设为 30 到 1800 秒。")
    for k in ("user_limit", "chat_limit", "total_limit", "keep_days", "preview_days"):
        positive(result[k], 3650 if k.endswith("_days") else 1000000)
    options(result)
    if result["edits"]:
        options(result, editing=True)
    return result


class Studio:
    def __init__(self, plugin, name):
        self.plugin = plugin
        self.ledger = plugin.ledger
        for route, method, description in (
            ("summary", "GET", "查看作品、任务和用量"),
            ("picture", "GET", "打开成图"),
            ("settings", "GET", "查看生图设置"),
            ("save", "POST", "保存生图设置"),
            ("resume", "POST", "只补看或交付已有成图"),
        ):
            plugin.context.register_web_api(
                f"/{name}/{route}", getattr(self, route), [method], description
            )

    async def summary(self):
        rows = self.ledger.recent(request.query.get("before", 0, type=float), 25)
        for job in rows:
            if job["id"] in self.plugin.previews:
                job["preview_key"] = str(self.plugin.previews[job["id"]][0])
        return json_response(
            {
                "jobs": rows,
                "labels": LABELS,
                "days": self.ledger.totals(),
                "today": self.ledger.usage()[0],
                "more": len(rows) == 25,
            }
        )

    async def picture(self):
        job = self.ledger.get(str(request.query.get("id", "")))
        idx = request.query.get("index", 0, type=int)
        small = request.query.get("size", "") != "original"
        if job and idx == 0 and small and job["id"] in self.plugin.previews:
            _, thumb = self.plugin.previews[job["id"]]
            return json_response(
                {"src": "data:image/jpeg;base64," + base64.b64encode(thumb).decode()}
            )
        item = (
            next((f for f in job["files"] if f["index"] == idx), None) if job else None
        )
        if item:
            path = self.ledger.file(item, small)
            if path.is_file():
                data = await asyncio.to_thread(path.read_bytes)
                fmt = "jpeg" if small else item["ext"]
                return json_response(
                    {
                        "src": "data:image/"
                        + fmt
                        + ";base64,"
                        + base64.b64encode(data).decode()
                    }
                )
        return error_response("图片不存在或已经过期。")

    async def settings(self):
        cfg = self.plugin.config
        return json_response(
            {
                "values": {
                    k: cfg.get(k, s["default"])
                    for k, s in SCHEMA.items()
                    if k != "api_key"
                },
                "has_key": bool(cfg.get("api_key")),
                "prompts": {"instructions": INSTRUCTIONS, "review": REVIEW},
                "providers": [
                    p.meta().id for p in self.plugin.context.get_all_providers()
                ],
                "linked": bool(self.plugin.room),
                "avatar_support": hasattr(self.plugin.room, "avatar_references"),
                "group_context_support": hasattr(self.plugin.room, "group_reference"),
                "native": bool(
                    getattr(
                        self.plugin.star("astrbot_plugin_gpt_web"),
                        "native_turns",
                        False,
                    )
                ),
            }
        )

    async def save(self):
        body = await request.json(default={})
        cfg = self.plugin.config
        try:
            fresh = configured(cfg, body.get("values"))
            if fresh["api_base"] and fresh["mode"] == "images":
                self.ledger.bind(connection(fresh))
            if fresh["enabled"] and fresh["mode"] == "images" and not fresh["api_base"]:
                connection(
                    fresh, self.plugin.context.get_provider_by_id(fresh["provider"])
                )
        except (Problem, ValueError) as exc:
            return error_response(
                str(exc) if isinstance(exc, Problem) else "请核对地址和模型。"
            )
        before = dict(cfg)
        cfg.update(fresh)
        try:
            cfg.save_config()
        except OSError:
            cfg.update(before)
            return error_response("未能保存到磁盘。")
        return await self.settings()

    async def resume(self):
        body = await request.json(default={})
        job = self.ledger.get(str(body.get("id", "")))
        if (
            not job
            or job["state"] not in HELD
            or not job["files"]
            or job["receipt"]
            or not self.plugin.available(job)
        ):
            return error_response("任务已处理、没有可用成图或原会话不可用。")
        if body.get("confirmed") is not True or job["updated"] != body.get("updated"):
            return error_response("请刷新并确认 QQ 还没有收到这批图。")
        if len(job["files"]) > 3 or any(
            not self.ledger.file(f).is_file()
            or (not job["seen"] and not self.ledger.file(f, True).is_file())
            for f in job["files"]
        ):
            return error_response("成图超出单次上限，或原图、看图副本已过期。")
        missing = [
            n
            for n in range(1, job["count"] + 1)
            if n not in {f["index"] for f in job["files"]}
        ]
        self.plugin.update(job, state="reviewing", error="", missing=missing)
        self.plugin.spawn(self.plugin.process(job))
        return json_response({"ok": True})
