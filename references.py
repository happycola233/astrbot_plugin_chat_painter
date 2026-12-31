"""Resolve selected pictures in QQ delivery order, within the current chat."""

from __future__ import annotations

import re
import time

from .settings import Problem

# These cues only narrow visual context. They never start a paid request.
POSITION = re.compile(
    r"第\s*([一二两三四五六七八九十\d]+)\s*[张幅版]|图\s*([一二三\d]+)"
)
FOLLOW = re.compile(
    r"刚才.{0,8}(图|张|幅|画|版)|上[一次面张幅].{0,5}(图|画|张|幅|版)|"
    r"这[张幅两三几]|那[张幅两三几]|哪[张幅个版]|[两三]张.{0,4}(比|都)|"
    r"你画的|刚画|再改|改成|换(个|成|一下|背景)|重画|重绘|照着|同款|再来一[张版]"
)
CN = {"一": 1, "二": 2, "两": 2, "三": 3}


def positions(text):
    return list(
        dict.fromkeys(
            CN.get(s, int(s) if s.isdecimal() and len(s) < 4 else -1)
            for pair in POSITION.findall(text or "")
            for s in pair
            if s
        )
    )


def previous(ledger, chat, uid, text, quote="", *, group=False):
    """Return stable public positions, never remap a missing #2 onto #1."""
    picks = positions(text)
    if not quote and not picks and not FOLLOW.search(text):
        return [], ""
    group = group and ":GroupMessage:" in chat
    rows = ledger.sent(
        chat, uid, quote=quote, after=0 if quote else time.time() - 900, group=group
    )
    if not rows:
        return [], ""
    if rows[0]["uid"] != uid and not group:
        return [], "引用的是别人的作品，不能直接改，请让对方提供图片。"
    if len(rows) > 1:
        if group and not re.search(r"最新|刚画|刚才|最后一批", text):
            # The model can still select a particular batch by message number.
            return [], ""
        if (
            picks
            and all(1 <= i <= len(rows[0]["order"]) for i in picks)
            and any(i > len(rows[1]["order"]) for i in picks)
        ):
            rows = rows[:1]
        elif not re.search(r"最新|刚画|刚才|最后一批", text):
            return [], "有两批可能的作品，请先让对方引用想看的那条消息。"
    job = rows[0]
    items = {f["index"]: f for f in job["files"]}
    order = job["order"]
    selected = picks or list(range(1, len(order) + 1))
    if any(i < 1 or i > len(order) for i in selected):
        return [], "这批没有对应编号，请先确认对方指哪张。"
    refs = []
    for i in selected:
        f = items[order[i - 1]]
        original = ledger.file(f)
        view = ledger.file(f, True)
        if not view.is_file() and not original.is_file():
            return [], "这张作品已过期，请让对方重新发图。"
        refs.append(
            {
                "slot": i,
                "source": f["ref"],
                "mid": job["receipt"],
                "original": original,
                "visual": view if view.is_file() else original,
                "guards": [
                    job["mid"],
                    *job.get("guards", []),
                    *(r["mid"] for r in job["parents"]),
                ],
            }
        )
    return refs, ""


def choose(refs, requested, text=""):
    if not requested:
        if positions(text) and any("visual" in r for r in refs):
            raise Problem("用户点名了已有作品，请指定对应参考图编号，不能用新画代替。")
        return []
    slots = [v for v in re.split(r"[,，、\s]+", str(requested).strip()) if v]
    available = {str(r["slot"]): r for r in refs}
    if (
        len(slots) > 3
        or not slots
        or len(set(slots)) != len(slots)
        or any(s not in available for s in slots)
    ):
        raise Problem("参考图编号无效，请先确认是哪张图。")
    return [available[s] for s in slots]


def delivered(ledger, chat, receipt, place):
    """Find an exact, delivered work. None means the bot sent an ordinary image."""
    job = ledger.by_receipt(chat, receipt)
    if job is None:
        return None
    guards = list(
        dict.fromkeys(
            [job["mid"], *job.get("guards", []), *(p["mid"] for p in job["parents"])]
        )
    )
    if (
        job["state"] not in ("sent", "partial")
        or any(ledger.recalled(chat, mid) for mid in [receipt, *guards])
        or not 1 <= place <= len(job["order"])
    ):
        raise Problem("这张作品未送达、已撤回或图序不符，请核对。")
    index = job["order"][place - 1]
    item = next((f for f in job["files"] if f["index"] == index), None)
    if not item or item.get("expired") or not ledger.file(item).is_file():
        raise Problem("作品原图已过期，请重新发图。")
    return {"source": item["ref"], "original": ledger.file(item), "guards": guards}


def select_group(requested, resolve):
    """Resolve only explicit choices. Aliases and #message:place may name the same picture."""
    if not requested:
        return []
    if not isinstance(requested, str) or len(requested) > 160:
        raise Problem("请按顺序填写参考图编号。")
    slots = [s for s in re.split(r"[,，、\s]+", requested.strip()) if s]
    if not 1 <= len(slots) <= 3:
        raise Problem("请选择一至三张参考图。")
    try:
        refs = [dict(resolve(s), slot=i) for i, s in enumerate(slots, 1)]
    except ValueError as exc:
        raise Problem(str(exc)) from exc
    if len({r["source"] for r in refs}) != len(refs):
        raise Problem("选择了重复的图片，请核对图序。")
    return refs


def avatar_selectors(raw, count):
    """A single order for the editing endpoint: ordinary sources, then portraits."""
    if not isinstance(raw, str) or len(raw) > 240:
        raise Problem("请按顺序填写要用的头像。")
    people = [v.strip() for v in re.split(r"[,，、]", raw) if v.strip()]
    if not people:
        raise Problem("没有选中头像，请确认要画谁。")
    if count + len(people) > 3:
        raise Problem("普通参考图和 QQ 头像合计最多 3 张，请先确认要用哪几张。")
    return people


def arrange(text, files):
    """A single chain. Return text pieces and image slot numbers."""
    parts = []
    remaining = list(range(1, len(files) + 1))
    for i, value in enumerate(
        re.split(r"\[图\s*([0-9]{1,5})\]", text.replace("[分段]", "\n"))
    ):
        if i % 2 == 0:
            if value.strip():
                parts.append(value)
        elif int(value) in remaining:
            remaining.remove(int(value))
            parts.append(int(value))
    return [*parts, *remaining]
