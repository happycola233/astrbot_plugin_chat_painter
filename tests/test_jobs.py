import time

import pytest
from astrbot_plugin_chat_painter.ledger import Ledger
from astrbot_plugin_chat_painter.references import (
    arrange,
    choose,
    delivered,
    previous,
    select_group,
)
from astrbot_plugin_chat_painter.settings import Connection, Problem, allowed

A = "foo:GroupMessage:111"
B = "foo:GroupMessage:222"
CONFIG = {"enabled": True, "groups": ["111"], "users": ["a"]}


def target(mid="1", uid="a", chat=A):
    return {"chat": chat, "uid": uid, "mid": mid}


def completed(db, mid="1"):
    j = db.claim(target(mid), {}, {}, ["cat", "rabbit"], [])
    for i in (2, 1):
        db.save(j, bytes([i]), ({"ext": "png"}, bytes([i * 10])), i, {})
    db.update(j, state="sent", receipt="qq" + mid, order=[2, 1])
    return j


def test_permissions_are_closed_by_default():
    assert not allowed({}, A, "a")
    assert allowed(CONFIG, A, "a") and not allowed(CONFIG, B, "a")
    assert not allowed(CONFIG, A, "b")
    assert not allowed(CONFIG, "foo:FriendMessage:a", "a")
    assert allowed({**CONFIG, "private": True}, "foo:FriendMessage:a", "a")
    assert not allowed({**CONFIG, "private": True}, "foo:FriendMessage:b", "a")


def test_lookup_follows_sent_order_and_explicit_quote(tmp_path):
    db = Ledger(tmp_path)
    j = completed(db)
    refs, _ = previous(db, A, "a", "刚才的第二张改一下")
    assert len(refs) == 1 and refs[0]["original"].read_bytes() == b"\1"
    assert choose(refs, "2") == refs
    with pytest.raises(Problem, match="参考图编号"):
        choose(refs, "", "把第二张换个帽子")
    assert not choose(refs, "", "再画一张全新的")
    with pytest.raises(Problem):
        choose(refs, "1")
    assert not previous(db, A, "b", "第二张", "qq1")[0]
    assert not previous(db, B, "a", "第二张", "qq1")[0]
    assert not previous(db, A, "a", "明天有空吗")[0]
    completed(db, "2")
    assert previous(db, A, "a", "第二张")[1]
    refs, _ = previous(db, A, "a", "都让我看看", "qq1")
    assert [r["source"] for r in refs] == [j["files"][1]["ref"], j["files"][0]["ref"]]
    assert [r["visual"].read_bytes() for r in refs] == [bytes([20]), bytes([10])]
    assert previous(db, A, "a", "第三张", "qq1")[1]
    assert arrange("A[图2]B[图2][图99]", j["files"]) == ["A", 2, "B", 1]
    db.db.close()


@pytest.mark.parametrize("mid", ["1", "qq1"])
def test_recall_survives_restart_and_only_tracks_our_chat(tmp_path, mid):
    db = Ledger(tmp_path)
    completed(db)
    db.recall(B, mid)
    db.recall(A, "other")
    db.recall(A, mid)
    db.db.close()
    db = Ledger(tmp_path)
    assert db.recalled(A, mid)
    assert not db.recalled(B, mid) and not db.recalled(A, "other")
    assert not previous(db, A, "a", "上一张", "qq1")[0]
    assert not previous(db, A, "a", "第二张")[0]
    db.db.close()


def test_claim_limits_and_restart(tmp_path):
    db = Ledger(tmp_path)
    first = db.claim(target(), {}, {}, ["a", "b"], [])
    with pytest.raises(Problem):
        db.claim(target("2"), {}, {}, ["x"], [])
    db.update(first, state="sent")
    with pytest.raises(Problem, match="已经处理"):
        db.claim(target(), {}, {}, ["a"], [])
    for key, t in (
        ("total_limit", target("2", "b", B)),
        ("chat_limit", target("2", "b")),
        ("user_limit", target("2", "a", B)),
    ):
        with pytest.raises(Problem, match="额度"):
            db.claim(t, {key: 2}, {}, ["x"], [])
    another = db.claim(target("3"), {}, {}, ["a"], [])
    native = db.claim(target("4", "b"), {}, {}, [], [], native=True)
    assert db.usage(A, "a") == [6, 6, 3]
    db.release(native)
    assert db.usage(A, "a") == [3, 3, 3]
    pending = db.claim(target("4", "b"), {}, {}, ["a"], [])
    db.update(pending, state="sending")
    db.db.close()
    db = Ledger(tmp_path)
    assert db.get(another["id"])["state"] == "cancelled"
    assert db.get(pending["id"])["state"] == "uncertain"
    assert db.usage(A, "a") == [3, 3, 2]
    db.db.close()


def test_no_forwarding_keys_between_hosts(tmp_path):
    db = Ledger(tmp_path)
    db.bind(Connection("https://a.example/v1", "fixture"))
    with pytest.raises(Problem):
        db.bind(Connection("https://b.example/v1", "fixture"))
    db.bind(Connection("https://b.example/v1", "different"))
    db.db.close()


def test_active_edit_protects_original_then_expires(tmp_path):
    db = Ledger(tmp_path)
    j = completed(db)
    old = time.time() - 2 * 86400
    j["created"] = old
    db.update(j)
    db.db.execute("UPDATE jobs SET created=? WHERE id=?", (old, j["id"]))
    db.db.commit()
    one, two = j["files"]
    edit = db.claim(target("3"), {}, {}, ["update"], [{"source": one["ref"]}])
    cfg = {"keep_days": 1, "preview_days": 3}
    db.expire(cfg)
    assert db.file(one).exists() and not db.file(two).exists()
    assert db.file(two, True).exists()
    db.update(edit, state="sent")
    db.expire(cfg)
    assert not db.file(one).exists()
    db.db.close()


def test_group_work_uses_exact_receipt_and_current_requester_limits(tmp_path):
    db = Ledger(tmp_path)
    job = completed(db)
    assert not previous(db, A, "b", "第二张", "qq1")[0]
    preview, _ = previous(db, A, "b", "第二张", "qq1", group=True)
    assert preview[0]["source"] == job["files"][0]["ref"]
    assert not previous(db, B, "b", "第二张", "qq1", group=True)[0]
    assert delivered(db, B, "qq1", 1) is None
    second = delivered(db, A, "qq1", 2)
    assert second["original"].read_bytes() == b"\1"
    assert second["guards"] == ["1"]
    with pytest.raises(Problem):
        delivered(db, A, "qq1", 3)
    retry = {**target("retry", "b"), "guards": second["guards"]}
    cfg = {"chat_limit": 2, "user_limit": 1}
    with pytest.raises(Problem, match="会话"):
        db.check_claim(retry, cfg, 1)
    assert db.usage(A, "b") == [2, 2, 0]
    cfg["chat_limit"] = 4
    db.check_claim(retry, cfg, 1)
    entry = db.claim(
        retry, cfg, {}, ["edit"], [{"mid": "qq1", "source": second["source"]}]
    )
    assert db.usage(A, "b") == [3, 3, 1]
    assert db.usage(A, "a") == [3, 3, 2]
    with pytest.raises(Problem, match="已经处理"):
        db.claim(retry, cfg, {}, ["edit"], [])
    db.update(entry, state="sent")
    with pytest.raises(Problem, match="个人"):
        db.check_claim(target("more", "b"), cfg, 1)
    db.db.close()


@pytest.mark.parametrize("mid", ["1", "qq1", "photo", "old_request"])
def test_recall_of_any_source_prevents_reuse_across_restarts(tmp_path, mid):
    db = Ledger(tmp_path)
    job = completed(db)
    db.update(
        job, guards=["old_request"], parents=[{"mid": "photo", "source": "qq-picture"}]
    )
    assert set(delivered(db, A, "qq1", 1)["guards"]) == {"1", "old_request", "photo"}
    db.recall(B, mid)
    assert delivered(db, A, "qq1", 1)
    db.recall(A, mid)
    db.db.close()
    db = Ledger(tmp_path)
    assert db.recalled(A, mid)
    assert not previous(db, A, "b", "第二张", "qq1", group=True)[0]
    with pytest.raises(Problem):
        delivered(db, A, "qq1", 1)
    db.db.close()


def test_no_fallback_to_another_batch_preview_or_unsent_work(tmp_path):
    db = Ledger(tmp_path)
    old = completed(db)
    new = completed(db, "2")
    assert previous(db, A, "b", "第二张", group=True) == ([], "")
    assert delivered(db, A, "qq1", 2)["source"] != delivered(db, A, "qq2", 2)["source"]
    db.file(old["files"][0]).unlink()
    assert db.file(old["files"][0], True).exists()
    with pytest.raises(Problem, match="过期"):
        delivered(db, A, "qq1", 2)
    db.update(new, state="uncertain")
    with pytest.raises(Problem):
        delivered(db, A, "qq2", 1)
    db.update(new, state="partial", order=[2])
    assert delivered(db, A, "qq2", 1)["source"] == new["files"][1]["ref"]
    with pytest.raises(Problem):
        delivered(db, A, "qq2", 2)
    db.db.close()


def test_explicit_choices_preserve_upload_order_and_cannot_repeat_an_alias():
    sources = {"1": "a", "#4:2": "a", "#2:1": "b"}

    def resolve(selector):
        if selector not in sources:
            raise ValueError("不可用")
        return {"source": sources[selector]}

    assert select_group("#2:1，#4:2", resolve) == [
        {"source": "b", "slot": 1},
        {"source": "a", "slot": 2},
    ]
    for invalid in ["1,1", "1,#4:2", "#4:9", "1,2,3,4", ",", ["1"], "x" * 200]:
        with pytest.raises(Problem):
            select_group(invalid, resolve)
