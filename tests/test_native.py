import base64
from types import SimpleNamespace

import pytest
from astrbot_plugin_chat_painter.native import NativeTurn


class Studio:
    limit = 3

    def __init__(self):
        self.config = {"mode": "responses"}
        self.launched = []
        self.ledger = SimpleNamespace(release=lambda j: j.update(released=True))

    def available(self, t):
        return True

    def claim(self, *args, **kw):
        return {"files": [], "seen": ""}

    def started(self, event, j):
        pass

    def update(self, j, **kw):
        j.update(kw)

    async def save_image(self, job, data, index, meta):
        job["files"].append(dict(**meta, index=index, data=data))
        job["files"].sort(key=lambda f: f["index"])

    def launch(self, event, j):
        self.launched.append(j)

    def failed(self, event, j, message):
        j.update(state="failed")


def image(tag):
    return {
        "id": tag,
        "type": "image_generation_call",
        "status": "completed",
        "result": base64.b64encode(tag.encode()).decode(),
    }


def msg(text):
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


def turn():
    service = Studio()
    obj = NativeTurn(service, None, {"provider": "p", "refs": []}, {"model": "art"})
    provider = SimpleNamespace(meta=lambda: SimpleNamespace(id="p"))
    assert obj.offer(provider) == {"type": "image_generation", "model": "art"}
    assert not obj.offer(provider)
    return obj


@pytest.mark.asyncio
async def test_out_of_order_duplicates_and_no_unreviewed_comments():
    t = turn()
    preview = image("B")
    await t.item(2, preview, False)
    assert "result" not in preview and not t.job["files"]
    await t.item(2, image("B"), True)
    await t.item(1, image("A"), True)
    out = [msg("先画一下"), image("A"), image("B"), msg("更喜欢[图2]")]
    await t.finish({"status": "completed", "output": out})
    assert all("result" not in o for o in out)
    assert t.job["text"] == "更喜欢[图2]" and t.job["seen"] == "native"
    assert [f["data"] for f in t.job["files"]] == [b"A", b"B"]
    await t.finish({"output": out})
    late = image("late")
    await t.item(9, late, True)
    assert "result" not in late and len(t.job["files"]) == 2
    t.interrupted()
    assert len(t.studio.launched) == 1


@pytest.mark.asyncio
async def test_no_final_text_requires_review_and_disconnected_never_repaints():
    t = turn()
    await t.finish(
        {"output": [msg("马上"), image("A"), dict(msg("等一下"), phase="commentary")]}
    )
    assert not t.job["seen"] and not t.final_text and len(t.studio.launched) == 1
    t = turn()
    await t.item(1, image("A"), True)
    t.interrupted()
    assert t.job["state"] == "uncertain" and not t.studio.launched
    assert t.job["files"][0]["index"] == 1 and t.job["count"] == 1
    t = turn()
    await t.finish({"output": [msg("你好")]})
    assert t.job["released"] and not t.studio.launched
