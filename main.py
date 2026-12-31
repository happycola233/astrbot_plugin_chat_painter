"""聊天生图 — One durable job, one vision pass and one QQ sender."""

from __future__ import annotations

import asyncio
import contextvars
import copy
import time

import httpx
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import Image, Plain, Reply
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import (
    AiocqhttpMessageEvent,
)

from .images import decode, inspect_image, request_one, validate_mask, visual_copy
from .ledger import LABELS, Ledger, QuotaExceeded, check
from .native import NativeTurn
from .references import (
    arrange,
    avatar_selectors,
    choose,
    delivered,
    previous,
    select_group,
)
from .review import review
from .settings import (
    GROUP_INSTRUCTIONS,
    INSTRUCTIONS,
    TOOL,
    Problem,
    allowed,
    connection,
    option_hint,
    options,
    positive,
    prompts,
)
from .studio import Studio

NAME = "astrbot_plugin_chat_painter"
ROOM = "astrbot_plugin_read_the_room"
WEB = "astrbot_plugin_gpt_web"
RUN = "read_the_room_run"
SESSION = "chat_painter_candidates"
ACCEPTED = "chat_painter_accepted"


def raw_chat(event):
    group = event.get_group_id()
    target = (
        f"GroupMessage:{group}" if group else f"FriendMessage:{event.get_sender_id()}"
    )
    return f"{event.get_platform_id()}:{target}"


def source(ref):
    return {
        k: ref[k]
        for k in ("source", "slot", "mid", "avatar", "label", "number", "place")
        if k in ref
    }


@register(NAME, "happycola233", "在 QQ 里画图、看图和接着改图", "0.5.0")
class ChatPainter(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config
        self.ledger = Ledger(StarTools.get_data_dir(NAME))
        self.tasks = set()
        self.withdrawn = {}
        self.queue = asyncio.Semaphore(1)
        self.closing = False
        self.page = Studio(self, NAME)
        self.previews = {}

    async def initialize(self):
        self.ledger.expire(self.config)
        self.spawn(self.cleanup())

    async def cleanup(self):
        while True:
            await asyncio.sleep(3600)
            self.ledger.expire(self.config)

    def spawn(self, coro):
        # No CURRENT_RUN, other plugins' request state or nested native tools.
        task = asyncio.create_task(coro, context=contextvars.Context())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def terminate(self):
        self.closing = True
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.ledger.db.close()

    def star(self, name):
        entry = self.context.get_registered_star(name)
        return entry.star_cls if entry and entry.activated else None

    @property
    def room(self):
        return getattr(self.star(ROOM), "paintings", None)

    @property
    def limit(self):
        return positive(self.config.get("max_count", 3), 3)

    def permitted(self, chat, uid):
        return not self.closing and allowed(self.config, chat, uid)

    def available(self, job):
        chat = job["chat"]
        if not self.permitted(chat, job["uid"]):
            return False
        if (job.get("_context") or job.get("group_context")) and (
            not job["linked"] or not self.group_enabled(chat)
        ):
            return False
        sources = job.get("parents", job.get("refs", []))
        mids = {job["mid"], *job.get("guards", []), *(p["mid"] for p in sources)}
        if any(
            (chat, mid) in self.withdrawn or self.ledger.recalled(chat, mid)
            for mid in mids
        ):
            return False
        if job["linked"]:
            room = self.room
            return bool(room and room.valid(job))
        return True

    @property
    def mixed_originals(self):
        return self.config.get("mode", "images") == "images" and self.config.get(
            "edits"
        )

    def avatar_enabled(self):
        return bool(
            self.mixed_originals
            and self.config.get("allow_avatars")
            and hasattr(self.room, "avatar_references")
        )

    def group_enabled(self, chat):
        return bool(
            ":GroupMessage:" in chat
            and self.mixed_originals
            and self.config.get("allow_group_context") is True
            and hasattr(self.room, "group_reference")
        )

    def related(self, chat, uid, text, quote, *, group=False):
        if not self.permitted(chat, uid):
            return [], ""
        if group and not self.group_enabled(chat):
            return [], ""
        refs, notice = previous(self.ledger, chat, uid, text, quote, group=group)
        if any((chat, r["mid"]) in self.withdrawn for r in refs):
            return [], "图片已撤回。"
        return refs, notice

    @filter.event_message_type(filter.EventMessageType.ALL, priority=200)
    async def recalls(self, event: AstrMessageEvent):
        if event.get_platform_name() != "aiocqhttp":
            return
        raw = event.message_obj.raw_message
        if not isinstance(raw, dict) or raw.get("notice_type") not in (
            "group_recall",
            "friend_recall",
        ):
            return
        chat = raw_chat(event)
        now = time.time()
        self.withdrawn = {k: v for k, v in self.withdrawn.items() if now - v < 86400}
        mid = str(raw.get("message_id") or "")
        if mid:
            self.withdrawn[chat, mid] = now
            self.ledger.recall(chat, mid)

    def channel(self):
        name = self.config.get("provider")
        provider = self.context.get_provider_by_id(name) if name else None
        selected = connection(self.config, provider)
        if self.config.get("api_base"):
            self.ledger.bind(selected)
        return selected

    def standalone(self, event, req):
        raw = event.message_obj.raw_message
        uid = str(event.get_sender_id())
        chat = raw_chat(event)
        if (
            not self.permitted(chat, uid)
            or not isinstance(raw, dict)
            or raw.get("post_type") != "message"
        ):
            return []
        mid = str(raw.get("message_id") or "")
        if not mid or uid == str(event.get_self_id()) or (chat, mid) in self.withdrawn:
            return []
        text = event.get_message_str()
        quote = next(
            (str(p.id) for p in event.get_messages() if isinstance(p, Reply)), ""
        )
        refs = [
            {"slot": i, "mid": mid, "source": f"attachment-{mid}-{i}", "component": p}
            for i, p in enumerate(
                (c for c in event.get_messages() if isinstance(c, Image)), 1
            )
            if i <= 3
        ]
        warning = ""
        if not refs:
            refs, warning = self.related(chat, uid, text, quote)
            if refs:
                req.image_urls = [str(r["visual"]) for r in refs]
        return [
            {
                "chat": chat,
                "uid": uid,
                "mid": mid,
                "number": 0,
                "request": text,
                "decision": 0,
                "linked": False,
                "refs": refs,
                "warning": warning,
            }
        ]

    @filter.on_llm_request(priority=-2000)
    async def offer(self, event: AstrMessageEvent, req: ProviderRequest):
        tools = req.func_tool
        if tools is None or not (tool := tools.get_tool(TOOL)):
            return
        tools.remove_tool(TOOL)
        event.set_extra(SESSION, None)
        event.set_extra("gpt_web_native_turn", None)
        if (
            self.closing
            or not self.config.get("enabled")
            or isinstance(event, AgentWakeupEvent)
            or event.get_platform_name() != "aiocqhttp"
            or not getattr(tool, "active", True)
        ):
            return
        run = event.get_extra(RUN)
        if run is not None:
            candidates = run.data.get("painting_candidates", [])
        else:
            candidates = self.standalone(event, req)
        if not candidates:
            return
        if run and (
            run.chat != raw_chat(event)
            or any(t["chat"] != run.chat or not t["linked"] for t in candidates)
        ):
            return
        provider = self.context.get_using_provider(event.unified_msg_origin)
        if (
            not provider
            or not hasattr(provider, "_prepare_chat_payload")
            or not hasattr(provider, "_query")
        ):
            return
        pc = provider.provider_config
        if pc.get("modalities") and "image" not in pc["modalities"]:
            return
        extra = pc.get("custom_extra_body") or {}
        if isinstance(extra, dict) and any(
            isinstance(t, dict) and t.get("type") == "image_generation"
            for t in extra.get("tools") or []
        ):
            logger.warning(
                "[聊天生图] 请移除提供商里手填的生图工具，避免绕过授权和额度。"
            )
            return
        portraits = bool(run and self.avatar_enabled())
        group = bool(
            run
            and self.group_enabled(run.chat)
            and any(t.get("_context") for t in candidates)
        )
        hints = []
        for t in candidates:
            t["provider"] = provider.meta().id
            label = f"#{t['number']}" if t["number"] else "当前消息"
            if t["warning"]:
                hints.append(label + "：" + t["warning"])
            else:
                if t.get("_context"):
                    hints.append(f"本次请求 {label} " + t["_hint"])
                else:
                    ids = "、".join(
                        f"{r['slot']}（{r['label']}）"
                        if r.get("label")
                        else str(r["slot"])
                        for r in t["refs"]
                    )
                    hints.append(f"{label} 可用参考图编号 {ids or '无'}")
                if portraits and (tags := self.room.avatar_hint(t)):
                    hints.append(f"{label} 头像标记（不含呼叫机器人）{tags}")
        candidates = [t for t in candidates if not t["warning"]]
        req.prompt = (
            (req.prompt or "")
            + "\n绘图范围（只在用户明确要画图、改图或重试时使用）："
            + "。".join(hints)
        )
        if not candidates:
            return
        mode = self.config.get("mode", "images")
        if mode == "responses":
            if (
                len(candidates) != 1
                or (run and len(run.targets) != 1)
                or not getattr(self.star(WEB), "native_turns", False)
                or pc.get("type") != "openai_responses"
            ):
                req.prompt += "。此轮原生绘图不可用，请勿承诺已开始。"
                return
            t = candidates[0]
            # Native tools can see every attached picture. An unrelated photo
            # may inform a normal chat reply but must not become an edit source.
            if (t["refs"] and not self.config.get("edits")) or len(
                req.image_urls or []
            ) != len(t["refs"]):
                return
            try:
                params = options(self.config, editing=bool(t["refs"]))
            except Problem as exc:
                logger.warning(f"[聊天生图] 原生工具配置需要检查 {exc}")
                req.prompt += "。本轮原生生图不可用，不要承诺已经开画。"
                return
            ext = NativeTurn(self, event, t, params)
            event.set_extra("gpt_web_native_turn", ext)
            req.prompt += (
                f"。最多 {self.limit} 张独立成品，图完成后可用[图1]等标记安排图文。"
                "使用会话的原生生图工具，请勿承诺能改变本轮预先设置的像素尺寸或画质。"
            )
        elif mode == "images":
            item = copy.copy(tool)
            item.parameters = copy.deepcopy(item.parameters)
            props = item.parameters.get("properties", {})
            item.description = self.config.get("instructions") or INSTRUCTIONS
            if self.room:
                item.description += " 群聊统计用群报。"
            item.description += f" 一次至多 {self.limit} 张。"
            if group:
                item.description += GROUP_INSTRUCTIONS
                if "prompt" in props:
                    props["prompt"]["description"] = (
                        "送去绘图的画面描述。改图时写明改哪里、保留什么。"
                        "prompt 和 variants 用图1、图2指代素材，例如把图1的猫脸换成图2的头像。"
                        "仅为区分人物时用图序。用户要求写进画面的昵称、题字等要原样保留。"
                    )
                if "references" in props:
                    props["references"]["description"] = (
                        "选中的参考图，按顺序填 #消息号:图序 或本次列出的编号，如 #28:2,#51:1。新画留空。"
                    )
            else:
                props.pop("resume_from", None)
            if portraits:
                item.description += (
                    " 仅在对方要求按头像画、画本人或群友合照等需要本人形象时选 avatars，"
                    "不用先查头像。本人=本次请求人，机器人=你，@1=本次消息第一位被@的群友。"
                )
                if group:
                    item.description += (
                        "允许按上下文填本群唯一姓名或称呼，不必本条点名。#28 表示第28条的作者，"
                        "#28@1 表示那条消息里第一位被@的群友。旧需求里的我用 #旧消息号。"
                    )
                elif run and ":GroupMessage:" in run.chat:
                    item.description += "没@时可填本条明确写出的群友名字。"
                else:
                    item.description += "私聊只可选本人和机器人。"
                item.description += (
                    "不能填 QQ 号或链接。"
                    "普通参考图在前，头像按填写顺序在后，共最多3张。用图序区分角色，切勿发送头像链接或账号。"
                    "人物不明或取图失败先让对方确认，不要改用文字猜画。"
                )
            else:
                props.pop("avatars", None)
            item.description += option_hint(self.config)
            if not self.config.get("edits"):
                item.description += " 当前接口只开了文生图，不能改图。"
            tools.add_tool(item)
            event.set_extra(SESSION, candidates)
        # Final text for a paid job is delivered only by its owner.
        event.set_extra("enable_streaming", False)

    def claim(self, target, params, descriptions, refs, native=False):
        fields = {
            k: v
            for k, v in target.items()
            if k not in ("refs", "warning") and not k.startswith("_")
        }
        fields["guards"] = list(
            dict.fromkeys(
                [
                    *target.get("guards", []),
                    *(mid for r in refs for mid in r.get("guards", [])),
                ]
            )
        )
        parents = [source(r) for r in refs]
        if not self.available(dict(fields, parents=parents)):
            raise Problem("请求、原图或权限已失效，请重新确认。")
        return self.ledger.claim(
            fields, self.config, params, descriptions, parents, native
        )

    def started(self, event, job):
        event.set_extra(ACCEPTED, job["id"])
        event.set_extra("chat_painter_mode", job["mode"])
        run = event.get_extra(RUN)
        if run:
            run.data["painting"] = job["id"]

    def update(self, job, **fields):
        self.ledger.update(job, **fields)
        if job["linked"] and not self.closing and self.room:
            try:
                self.room.progress(job, LABELS[job["state"]])
            except Exception as exc:  # noqa: BLE001 - optional UI must not interrupt delivery
                logger.warning(f"[聊天生图] 决策同步失败 {type(exc).__name__}")

    def select_material(self, target, references, mask, resume_from):
        """The model can select a source, never a different requester or destination."""
        chat = target["chat"]
        if target.get("_context"):
            if not target["linked"] or not self.group_enabled(chat):
                raise Problem("当前会话没有开启群聊上下文选图。")

            def work(mid, place):
                return delivered(self.ledger, chat, mid, place)

            def resolve(selector):
                return self.room.group_reference(target, selector, work)

            guards = [mid for _, mid in target["_chain"]]
            if resume_from:
                try:
                    guards.extend(
                        self.room.previous_request(
                            target, resume_from, bool(references)
                        )
                    )
                except ValueError as exc:
                    raise Problem(str(exc)) from exc
            refs = select_group(references, resolve)
            masks = select_group(mask, resolve) if mask else []
            target = dict(
                target,
                guards=guards,
                resume_from=resume_from,
                group_context=True,
            )
        else:
            if resume_from:
                raise Problem("本轮不支持从群聊记录恢复需求。")
            refs = choose(target["refs"], references, target["request"])
            masks = choose(target["refs"], mask) if mask else []
        if mask:
            if not refs or not self.config.get("allow_mask"):
                raise Problem("蒙版编辑需要先允许蒙版并选择原图。")
            if len(masks) != 1 or masks[0]["source"] in {r["source"] for r in refs}:
                raise Problem("请指定一张单独的 PNG 蒙版。")
            entry = dict(masks[0], mask=True)
            if target.get("_context"):
                entry["slot"] = len(refs) + 1
            refs.append(entry)
        return target, refs

    @filter.llm_tool(name=TOOL)
    async def paint_image(
        self,
        event: AstrMessageEvent,
        prompt: str,
        number: int = 0,
        count: int = 1,
        references: str = "",
        size: str = "",
        quality: str = "",
        background: str = "",
        output_format: str = "",
        mask: str = "",
        variants: str = "",
        verbatim: bool = False,
        avatars: str = "",
        resume_from: int = 0,
    ):
        """用户明确要画图、改图时使用，提交后等待程序交付。

        Args:
            prompt(string): 要画的内容，改图时说明改哪里、保留什么。
            number(number): 本轮发起请求的消息编号，聊天记录里 # 后的数字。只有一条时可省略。
            count(number): 独立成图张数，默认一张。
            references(string): 改图时填写本轮可用参考图编号，如 2 或 1,2。新画留空。
            size(string): 按需求选宽高比，如 1:1、9:16、16:9，也可填开放的像素尺寸。无需指定时留空。
            quality(string): 只在明确要求时填工具说明中允许的画质档位，默认留空。
            background(string): 用户需要透明底时选 transparent，需要不透明时选 opaque。没要求就留空。
            output_format(string): 明确要求文件格式时填已开放的 png、jpeg、webp 或 gif。默认留空。
            mask(string): 仅用户明确提供编辑蒙版时填一个独立的参考图编号，不要在 references 里重复。
            variants(string): 多张不同设计时用三个竖线 ||| 分隔每版的完整描述，否则留空。
            verbatim(boolean): 用户要求把该消息全文原样作为绘图提示时才填 true。
            avatars(string): 可选 QQ 头像，按顺序用逗号分隔，如 本人,@1 或 小雨,机器人。只选明确要画的人。
            resume_from(number): 续画或重试时填本群旧需求的消息编号。仍需明确提供画面描述和所需素材。
        """
        candidates = event.get_extra(SESSION) or []
        if not candidates or self.config.get("mode", "images") != "images":
            return "本轮未授权绘图。"
        if event.get_extra(ACCEPTED):
            return "已经受理，不能重复提交。"
        try:
            if any(
                isinstance(v, bool) or not isinstance(v, int) or v < 0
                for v in (number, resume_from)
            ):
                raise Problem("请用非负整数填写消息编号。")
            matches = [t for t in candidates if not number or t["number"] == number]
            run = event.get_extra(RUN)
            if len(matches) != 1 or (run and len(run.targets) > 1 and not number):
                raise Problem(
                    "number 请选择本轮请求消息 "
                    + "、".join(f"#{t['number']}" for t in candidates)
                    + (
                        "，旧需求编号填 resume_from。"
                        if any(t.get("_context") for t in candidates)
                        else "。"
                    )
                )
            t = matches[0]
            if t["linked"] and (
                not run
                or run.chat != t["chat"]
                or run.chat != raw_chat(event)
                or not any(
                    m.no == t["number"]
                    and m.mid == t["mid"]
                    and m.uid == t["uid"]
                    and not m.recalled
                    and not m.hidden
                    and not m.is_self
                    for m in run.targets
                )
                or (
                    t.get("_context")
                    and t["_context"] is not run.data.get("paint_context")
                )
            ):
                raise Problem("请选本轮仍有效的请求，旧需求不能作为计费消息。")
            if not self.available(t) or (
                run and (run.cancelled or run.data.get("pictures"))
            ):
                raise Problem("原消息已失效、会话不可用或这一轮正在画群报。")
            # A failed edit must not be retried as a paid, text-only approximation.
            needs = event.get_extra("chat_painter_materials") or {}
            supplied = {
                name
                for name, value in (
                    ("参考图", references),
                    ("头像", avatars),
                    ("蒙版", mask),
                    ("旧需求", resume_from),
                )
                if value
            }
            missing = set(needs.get(t["mid"], ())) - supplied
            if missing:
                raise Problem(
                    "缺少之前指定的" + "、".join(sorted(missing)) + "，不能省略后重画。"
                )
            needs[t["mid"]] = sorted(supplied)
            event.set_extra("chat_painter_materials", needs)
            t, refs = self.select_material(t, references, mask, resume_from)
            if avatars and (not t["linked"] or not self.avatar_enabled()):
                raise Problem("当前会话没有开启 QQ 头像参考，请让对方直接发图。")
            if avatars and mask:
                raise Problem("头像合照不能同时指定编辑蒙版。")
            people = avatar_selectors(avatars, len(refs)) if avatars else []
            if refs and not self.config.get("edits"):
                raise Problem("此渠道未开启改图，不能用文生图代替。")
            if not isinstance(verbatim, bool):
                raise Problem("原文直传参数须为布尔值。")
            desc = prompts(prompt, count, variants, t["request"], verbatim)
            params = options(
                self.config,
                size,
                quality,
                background=background,
                output_format=output_format,
                editing=bool(refs or people),
            )
            if mask and params.get("output_format") == "gif":
                raise Problem("GIF 不支持编辑蒙版。")
            channel = self.channel()
            if people:
                self.ledger.check_claim(t, self.config, len(desc))
                try:
                    portraits = await self.room.avatar_references(t, people)
                    for portrait in portraits:
                        portrait["asset"] = await asyncio.to_thread(
                            inspect_image, portrait.pop("data")
                        )
                except ValueError as exc:
                    raise Problem(str(exc)) from exc
                if (
                    len(portraits) != len(people)
                    or not self.avatar_enabled()
                    or not self.available(t)
                    or (run and (run.cancelled or run.data.get("pictures")))
                    or event.get_extra(ACCEPTED)
                ):
                    raise Problem("原消息、头像或绘图权限已失效。")
                for portrait in portraits:
                    slot = len(refs) + 1
                    refs.append(
                        dict(
                            portrait,
                            slot=slot,
                            mid=portrait.get("mid", t["mid"]),
                            source=f"avatar-{t['mid']}-{slot}",
                        )
                    )
            job = self.claim(t, params, desc, refs)
        except QuotaExceeded as exc:
            if run and t.get("_context"):
                run.data["paint_denied"] = t["_context"].quota_note(
                    t["number"], refs, people, len(desc)
                )
            return "未提交：" + str(exc)
        except Problem as exc:
            return "未提交：" + str(exc)
        if run:
            run.data.pop("paint_denied", None)
        self.started(event, job)
        self.update(job, state="queued", mask_slot=refs[-1]["slot"] if mask else None)
        self.launch(event, job, channel, refs)
        return f"已排队 {len(desc)} 张，成图会另行交给你看并统一回复。不要再调用工具或自行发送。"

    @filter.on_llm_response(priority=-150000)
    async def pending(self, event: AstrMessageEvent, response: LLMResponse):
        # Outside the chat plugin, AstrBot persists this reply even if hidden.
        # Never record a claim that the agent has already drawn or sent the files.
        if (
            event.get_extra("chat_painter_mode") == "images"
            and response.role == "assistant"
        ):
            response.completion_text = "[绘图任务已受理，成图由插件另行交付]"

    @filter.on_decorating_result(priority=200000)
    async def suppress(self, event: AstrMessageEvent):
        if event.get_extra(ACCEPTED):
            result = event.get_result()
            if result and result.is_llm_result():
                result.chain = []

    def launch(self, event, job, channel=None, refs=None):
        run = event.get_extra(RUN)
        self.spawn(self.process(job, channel, refs or [], run.done if run else None))

    async def save_image(self, job, data, index, meta):
        prepared = await asyncio.to_thread(check, data)
        self.ledger.save(job, data, prepared, index, meta)
        self.update(job)

    def failed(self, event, job, message):
        self.update(job, state="failed", error=message)
        run = event.get_extra(RUN) if event else None
        self.spawn(
            self.notify(job, "这次没画成，没有自动重试。", run.done if run else None)
        )

    async def notify(self, job, text, done):
        try:
            if done:
                await asyncio.wait_for(done.wait(), 190)
            if self.available(job):
                await self.deliver(job, [], notice=text)
        except Exception as exc:  # noqa: BLE001 - never expose an adapter payload
            logger.warning(f"[聊天生图] 通知未确认 {type(exc).__name__}")

    async def draw(self, job, channel, refs):
        async with self.queue:
            if not self.available(job):
                self.update(job, state="cancelled", units=0)
                return
            sources = []
            for ref in refs:
                if "avatar" in ref:
                    sources.append(ref["asset"])
                    continue
                elif "component" in ref:
                    raw = decode(
                        await asyncio.wait_for(ref["component"].convert_to_base64(), 20)
                    )
                else:
                    path = ref["original"]
                    if not path.is_file():
                        raise Problem("参考图原件已过期，请重新上传。")
                    raw = await asyncio.to_thread(path.read_bytes)
                sources.append(await asyncio.to_thread(inspect_image, raw))
            mask = sources.pop() if refs and refs[-1].get("mask") else None
            if mask:
                await asyncio.to_thread(validate_mask, sources[0], mask)

            async def preview(data):
                if not self.available(job):
                    return
                await asyncio.to_thread(inspect_image, data)
                thumb = await asyncio.to_thread(visual_copy, data)
                self.previews[job["id"]] = (time.monotonic_ns(), thumb)

            timeout = positive(self.config.get("timeout", 600), 1800)
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout, connect=20), trust_env=False
            ) as client:
                for i, desc in enumerate(job["prompts"], 1):
                    if not self.available(job):
                        self.update(job, state="cancelled", units=job["attempts"])
                        return
                    if (
                        self.config.get("mode", "images") != "images"
                        or self.channel() != channel
                        or str(self.config.get("model") or "").strip()
                        != job["params"].get("model", "")
                        or (refs and not self.config.get("edits"))
                        or (mask and not self.config.get("allow_mask"))
                        or any(
                            not self.avatar_enabled()
                            or not self.room.avatar_allowed(ref["avatar_uid"])
                            for ref in refs
                            if "avatar" in ref
                        )
                    ):
                        raise Problem("渠道设置已变更，已停止未发出的请求。")
                    self.update(job, state="drawing", attempts=i)
                    try:
                        async with asyncio.timeout(timeout):
                            data, meta = await request_one(
                                client,
                                channel,
                                job["params"],
                                desc,
                                sources,
                                self.config.get("download_hosts", []),
                                mask=mask,
                                on_preview=preview,
                            )
                        await self.save_image(job, data, i, meta)
                    except (TimeoutError, httpx.TransportError):
                        self.update(
                            job,
                            state="uncertain",
                            units=i,
                            error=f"第 {i} 张连接中断，请核对上游。",
                        )
                        return
                    except (Problem, httpx.HTTPError, OSError) as exc:
                        message = (
                            str(exc) if isinstance(exc, Problem) else "请求或保存失败。"
                        )
                        self.update(job, units=i, error=message)
                        break
                    finally:
                        self.previews.pop(job["id"], None)
            self.update(
                job, missing=list(range(len(job["files"]) + 1, job["count"] + 1))
            )

    async def process(self, job, channel=None, refs=(), done=None):
        try:
            if channel:
                await self.draw(job, channel, refs)
            if job["state"] in ("cancelled", "uncertain"):
                return
            if done:
                await asyncio.wait_for(done.wait(), 190)
            if not self.available(job):
                self.update(job, state="cancelled", error="原消息或使用权限已失效。")
                return
            if not job["files"]:
                self.failed(None, job, job["error"] or "未收到成图。")
                return
            if not job["seen"]:
                self.update(job, state="reviewing")
                try:
                    provider = self.context.get_provider_by_id(job["provider"])
                    (
                        _,
                        persona,
                        _,
                    ) = await self.context.persona_manager.resolve_selected_persona(
                        umo=job["chat"], platform_name="aiocqhttp"
                    )
                    if not self.available(job):
                        self.update(job, state="cancelled")
                        return
                    paths = [str(self.ledger.file(f, True)) for f in job["files"]]
                    text = await review(
                        provider,
                        (persona or {}).get("prompt", ""),
                        job,
                        paths,
                        self.config.get("review"),
                    )
                    if job.get("missing"):
                        text += (
                            "\n这次只收到 "
                            + str(len(paths))
                            + " 张，缺少第 "
                            + "、".join(map(str, job["missing"]))
                            + " 张。"
                        )
                    self.update(job, text=text, seen="vision")
                except Exception as exc:  # noqa: BLE001 - preserve results on provider failures
                    why = str(exc) if isinstance(exc, Problem) else type(exc).__name__
                    self.update(
                        job, state="review_failed", error="成图已保存，等待补看。" + why
                    )
                    await self.notify(
                        job,
                        "图已经画好了，但我还没能看到成图。先留着，不会重新画。",
                        None,
                    )
                    return
            data = [
                await asyncio.to_thread(self.ledger.file(f).read_bytes)
                for f in job["files"]
            ]
            if not self.available(job):
                self.update(job, state="cancelled")
                return
            self.update(job, state="sending")
            async with asyncio.timeout(60):
                result = await self.deliver(job, data)
            if not result:
                self.update(job, state="undelivered", error="发送前检查没有通过。")
            elif not result[0]:
                self.update(job, state="uncertain", error="QQ 未确认，未重发。")
            else:
                receipt, order = result
                self.update(
                    job,
                    state="partial" if job.get("missing") else "sent",
                    receipt=receipt,
                    order=order,
                )
        except asyncio.CancelledError:
            self.update(
                job,
                state="uncertain" if job["attempts"] else "cancelled",
                units=job["attempts"],
                error="插件停止，未自动重试。",
            )
            raise
        except Exception as exc:  # noqa: BLE001 - freeze uncertain jobs, no paid retries
            message = str(exc) if isinstance(exc, Problem) else type(exc).__name__
            logger.warning(f"[聊天生图] 任务 {job['id']} {job['state']} {message}")
            if not job["attempts"]:
                self.update(job, units=0)
                self.failed(None, job, message)
            else:
                self.update(job, state="uncertain", error=message)

    async def deliver(self, job, images, notice=""):
        if job["linked"]:
            room = self.room
            if not room:
                return
            return await room.deliver(
                job, images, lambda: self.available(job), notice=notice
            )
        platform, kind, dest = job["chat"].split(":", 2)
        group = kind == "GroupMessage"
        bot = self.context.get_platform_inst(platform).get_client()
        parts = [Reply(id=job["mid"])] if group else []
        order = []
        for piece in [notice] if notice else arrange(job["text"], job["files"]):
            if isinstance(piece, str):
                parts.append(Plain(piece))
            else:
                order.append(job["files"][piece - 1]["index"])
                parts.append(Image.fromBytes(images[piece - 1]))
        payload = await AiocqhttpMessageEvent._parse_onebot_json(MessageChain(parts))
        if not self.available(job):
            return
        dest_args = {"group_id" if group else "user_id": int(dest)}
        result = await bot.call_action(
            "send_group_msg" if group else "send_private_msg",
            message=payload,
            **dest_args,
        )
        return str((result or {}).get("message_id") or ""), order
