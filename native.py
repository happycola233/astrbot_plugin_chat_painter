"""One optional Responses turn. Only GPT 联网 touches AstrBot's provider class."""

from __future__ import annotations

from .images import decode
from .settings import Problem


def get(item, key, default=None):
    return (
        item.get(key, default)
        if isinstance(item, dict)
        else getattr(item, key, default)
    )


def pop_result(item):
    result = get(item, "result")
    if result:
        if isinstance(item, dict):
            item.pop("result", None)
        else:
            item.result = None
    return result


class NativeTurn:
    def __init__(self, studio, event, target, params):
        self.studio, self.event, self.target, self.params = (
            studio,
            event,
            target,
            params,
        )
        self.job, self.started, self.closed = None, False, False
        self.ids = {}
        self.messages = {}
        self.errors = []
        self.completed = False
        self.final_text = ""

    def offer(self, provider):
        if (
            self.started
            or self.closed
            or not self.studio.available(self.target)
            or self.studio.config.get("mode") != "responses"
        ):
            return
        if self.target["provider"] != provider.meta().id:
            return
        try:
            self.job = self.studio.claim(
                self.target, self.params, [], self.target["refs"], native=True
            )
        except Problem:
            self.closed = True
            return
        self.started = True
        return {"type": "image_generation", **self.params}

    async def item(self, index, item, done):
        kind = get(item, "type")
        if self.closed:
            if kind == "image_generation_call":
                pop_result(item)
            return
        if kind == "message" and done:
            if get(item, "phase") not in ("commentary", "analysis"):
                self.messages[index] = "".join(
                    get(p, "text", "") or ""
                    for p in get(item, "content", []) or []
                    if get(p, "type") == "output_text"
                ).strip()
            return
        if kind != "image_generation_call":
            return
        call_id = str(get(item, "id") or f"at-{index}")
        data = pop_result(item)
        if call_id not in self.ids:
            self.ids[call_id] = index
            self.studio.started(self.event, self.job)
            self.studio.update(self.job, state="drawing", attempts=len(self.ids))
        if not done or not data or get(item, "status") not in (None, "completed"):
            return
        if any(f["call"] == call_id for f in self.job["files"]):
            return
        try:
            await self.studio.save_image(
                self.job,
                decode(data),
                self.ids[call_id] + 1,
                {
                    "call": call_id,
                    "reported_model": str(get(item, "model") or "")[:120],
                    "revised": str(get(item, "revised_prompt") or "")[:16000],
                    "reported_quality": str(get(item, "quality") or "")[:40],
                    "reported_background": str(get(item, "background") or "")[:40],
                    "reported_complexity": str(get(item, "complexity") or "")[:40],
                    "reported_format": str(get(item, "output_format") or "")[:40],
                },
            )
        except (Problem, OSError):
            self.errors.append("有一张图片未能保存。")

    async def finish(self, response):
        for index, item in enumerate(get(response, "output") or []):
            await self.item(index, item, True)
        if self.closed:
            return
        self.completed = response is not None and get(response, "status") in (
            None,
            "completed",
        )
        if not self.ids:
            self.studio.ledger.release(self.job)
            self.closed = True
            return
        self.closed = True
        last = max(self.ids.values())
        self.final_text = "\n".join(
            self.messages[i] for i in sorted(self.messages) if i > last
        ).strip()
        job = self.job
        # Stream output indices count prose and reasoning too. A work's index
        # is its one-based place among image calls only.
        calls = self.number_images()
        self.studio.update(
            job,
            count=len(calls),
            units=len(calls),
            error=" ".join(dict.fromkeys(self.errors)),
            missing=[
                n
                for n, k in enumerate(calls, 1)
                if not any(f["call"] == k for f in job["files"])
            ],
        )
        if not self.completed or len(calls) > self.studio.limit:
            self.studio.update(
                job, state="uncertain", error="原生返回不完整或超过张数上限，请核对。"
            )
        elif not job["files"]:
            self.studio.failed(self.event, job, "原生工具没有返回完整图片。")
        else:
            if self.final_text and not job["missing"]:
                self.studio.update(job, text=self.final_text, seen="native")
            self.studio.launch(self.event, job)

    def number_images(self):
        calls = sorted(self.ids, key=self.ids.get)
        for item in self.job["files"]:
            item["index"] = calls.index(item["call"]) + 1
        return calls

    def interrupted(self):
        if not self.closed and self.job:
            self.closed = True
            if self.ids:
                self.job["count"] = len(self.number_images())
            self.studio.update(
                self.job, state="uncertain", error="原生请求中断，结果待核对。"
            )
