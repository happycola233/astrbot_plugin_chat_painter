"""Persistent per-message claims, billing reservations and file lineage."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from datetime import date, timedelta
from pathlib import Path

from .images import inspect_image, visual_copy
from .settings import Problem, positive

ACTIVE = ("reserved", "queued", "drawing", "reviewing", "sending")
HELD = ("review_failed", "uncertain", "undelivered")
LABELS = {
    "reserved": "原生请求中",
    "queued": "排队中",
    "drawing": "绘制中",
    "reviewing": "看成图",
    "sending": "正在发送",
    "sent": "已发送",
    "partial": "部分送达",
    "failed": "未画成",
    "cancelled": "已取消",
    "review_failed": "待补看",
    "uncertain": "待核对",
    "undelivered": "未交付",
}


class QuotaExceeded(Problem):
    """Nothing has been reserved or dispatched. A later request may try again."""


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def check(data: bytes):
    picture = inspect_image(data)
    return (
        {
            "digest": hashlib.sha256(data).hexdigest(),
            "ext": picture.ext,
            "width": picture.width,
            "height": picture.height,
            "frames": picture.frames,
        },
        visual_copy(data),
    )


class Ledger:
    """Only the main event loop writes the ledger. No transaction crosses an await."""

    def __init__(self, root):
        self.path = Path(root)
        self.path.mkdir(exist_ok=True, parents=True)
        self.db = sqlite3.connect(self.path / "works.db")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, day TEXT NOT NULL, chat TEXT NOT NULL,
            uid TEXT NOT NULL, mid TEXT NOT NULL, created REAL NOT NULL,
            state TEXT NOT NULL, units INTEGER NOT NULL, receipt TEXT NOT NULL,
            info TEXT NOT NULL, UNIQUE(chat,mid));
          CREATE INDEX IF NOT EXISTS daily ON jobs(day,chat,uid);
          CREATE INDEX IF NOT EXISTS previous ON jobs(chat,uid,created);
          CREATE INDEX IF NOT EXISTS receipts ON jobs(chat,receipt);
          CREATE TABLE IF NOT EXISTS channels(
            fingerprint TEXT PRIMARY KEY, destination TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS recalls(
            chat TEXT NOT NULL, mid TEXT NOT NULL, PRIMARY KEY(chat,mid));
        """)
        for row in self.db.execute(
            "SELECT id FROM jobs WHERE state IN (?,?,?,?,?)", ACTIVE
        ).fetchall():
            job = self.get(row["id"])
            if job["state"] == "queued":
                self.update(
                    job, state="cancelled", units=0, error="重启前还没开始，已取消。"
                )
            else:
                self.update(
                    job,
                    state="uncertain",
                    error="运行中断，请核对渠道与 QQ 记录。未自动重试。",
                )

    def get(self, job_id):
        row = self.db.execute("SELECT info FROM jobs WHERE id=?", (job_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def bind(self, connection):
        """Also enforce address/key pairing when edited in AstrBot's generic form."""
        key = hashlib.sha256(connection.key.encode()).hexdigest()
        destination = hashlib.sha256(connection.base.encode()).hexdigest()
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO channels VALUES(?,?)", (key, destination)
            )
            saved = self.db.execute(
                "SELECT destination FROM channels WHERE fingerprint=?", (key,)
            ).fetchone()
            if saved[0] != destination:
                raise Problem(
                    "这把独立 API Key 已用于其他地址。请填写新地址对应的 API Key。"
                )

    def usage(self, chat="", uid=""):
        row = self.db.execute(
            "SELECT SUM(units), SUM(CASE WHEN chat=? THEN units END),"
            " SUM(CASE WHEN uid=? THEN units END) FROM jobs WHERE day=?",
            (chat, uid, date.today().isoformat()),
        ).fetchone()
        return [n or 0 for n in row]

    def recall(self, chat, mid):
        # Only keep IDs connected to our work, never a log of unrelated recalls.
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE chat=? AND (mid=? OR receipt=? OR EXISTS ("
            "SELECT 1 FROM json_each(jobs.info,'$.parents') p WHERE json_extract(p.value,'$.mid')=?)"
            " OR EXISTS (SELECT 1 FROM json_each(jobs.info,'$.guards') g WHERE g.value=?))",
            (chat, mid, mid, mid, mid),
        ).fetchone():
            with self.db:
                self.db.execute(
                    "INSERT OR IGNORE INTO recalls VALUES(?,?)", (chat, mid)
                )

    def recalled(self, chat, mid):
        return bool(
            self.db.execute(
                "SELECT 1 FROM recalls WHERE chat=? AND mid=?", (chat, mid)
            ).fetchone()
        )

    def check_claim(self, target, config, count):
        """Check before fetching portraits and again atomically when reserving."""
        chat, mid, uid = target["chat"], target["mid"], target["uid"]
        if not mid or not chat or not uid:
            raise Problem("找不到明确的原消息。")
        if count < 1 or count > positive(config.get("max_count", 3), 3):
            raise Problem("张数超过单次上限，请减少张数。")
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE chat=? AND mid=?", (chat, mid)
        ).fetchone():
            raise Problem("这条消息已经处理过，不会再次扣额。")
        if self.db.execute(
            "SELECT 1 FROM jobs WHERE chat=? AND uid=? AND state IN (?,?,?,?,?)",
            (chat, uid, *ACTIVE),
        ).fetchone():
            raise Problem("这位用户上一批还在处理，等完成后再改图。")
        used = self.usage(chat, uid)
        for n, key, label, default in zip(
            used,
            ("total_limit", "chat_limit", "user_limit"),
            ("全局", "会话", "个人"),
            (30, 12, 5),
        ):
            if n + count > positive(config.get(key, default)):
                raise QuotaExceeded(label + "今日剩余额度不足。")

    def claim(self, target, config, params, prompts, parents, native=False):
        chat, mid, uid = target["chat"], target["mid"], target["uid"]
        count = len(prompts) if not native else positive(config.get("max_count", 3), 3)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.check_claim(target, config, count)
            day = date.today().isoformat()
            now = time.time()
            job = dict(
                **target,
                id=uuid.uuid4().hex,
                created=now,
                updated=now,
                day=day,
                mode="responses" if native else "images",
                state="reserved" if native else "queued",
                params=params,
                prompts=prompts,
                parents=parents,
                count=count,
                units=count,
                attempts=0,
                files=[],
                order=[],
                receipt="",
                seen="",
                text="",
                error="",
            )
            self.db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    job["id"],
                    day,
                    chat,
                    uid,
                    mid,
                    now,
                    job["state"],
                    count,
                    "",
                    pack(job),
                ),
            )
        return job

    def release(self, job):
        """A normal text reply did not use a native tool."""
        with self.db:
            self.db.execute(
                "DELETE FROM jobs WHERE id=? AND state='reserved'", (job["id"],)
            )

    def update(self, job, **changes):
        job.update(changes, updated=time.time())
        with self.db:
            self.db.execute(
                "UPDATE jobs SET info=?, state=?, units=?, receipt=? WHERE id=?",
                (pack(job), job["state"], job["units"], job["receipt"], job["id"]),
            )

    def save(self, job, data, prepared, index, meta):
        info, small = prepared
        ref = f"{job['id']}-{index}"
        item = {**meta, **info, "index": index, "ref": ref}
        self.file(item).write_bytes(data)
        self.file(item, small=True).write_bytes(small)
        job["files"].append(item)
        job["files"].sort(key=lambda i: i["index"])
        self.update(job)
        return item

    def file(self, item, small=False):
        # Both parts come from locally generated IDs and decoded image type.
        suffix = "view.jpg" if small else item["ext"]
        return self.path / f"{item['ref']}.{suffix}"

    def sent(self, chat, uid, *, quote="", after=0, group=False):
        where, args = " AND uid=?", (uid,)
        if quote:
            where, args = " AND receipt=?", (quote,)
        elif group and ":GroupMessage:" in chat:
            where, args = "", ()
        rows = self.db.execute(
            f"SELECT info FROM jobs WHERE chat=?{where} AND receipt<>''"
            " AND state IN ('sent','partial') AND created>=? ORDER BY created DESC LIMIT 2",
            (chat, *args, after),
        ).fetchall()
        results = [json.loads(r[0]) for r in rows]
        if results and any(
            self.recalled(chat, mid)
            for mid in (
                results[0]["receipt"],
                results[0]["mid"],
                *results[0].get("guards", []),
                *(parent["mid"] for parent in results[0]["parents"]),
            )
        ):
            return []
        return results

    def by_receipt(self, chat, receipt):
        """An exact QQ message, including an unusable one. Never fall back to a different job."""
        if not receipt:
            return None
        rows = self.db.execute(
            "SELECT info FROM jobs WHERE chat=? AND receipt=? LIMIT 2",
            (chat, receipt),
        ).fetchall()
        if len(rows) > 1:
            raise Problem("作品回执重复，请重新发图。")
        return json.loads(rows[0][0]) if rows else None

    def recent(self, before=0, limit=40):
        return [
            json.loads(r[0])
            for r in self.db.execute(
                "SELECT info FROM jobs WHERE created<? AND state<>'reserved' ORDER BY created DESC LIMIT ?",
                (before or time.time() + 1, limit),
            )
        ]

    def totals(self):
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT day, SUM(units) units, COUNT(*) jobs, SUM(state IN ('sent','partial')) sent,"
                " SUM(mode='responses') native FROM (SELECT *,json_extract(info,'$.mode') mode FROM jobs)"
                " WHERE day>=? AND state<>'reserved' GROUP BY day ORDER BY day DESC",
                ((date.today() - timedelta(days=29)).isoformat(),),
            )
        ]

    def expire(self, config):
        now = time.time()
        protected = {
            p["source"]
            for row in self.db.execute(
                "SELECT info FROM jobs WHERE state IN (?,?,?,?,?)", ACTIVE
            )
            for p in json.loads(row[0])["parents"]
        }
        keep = positive(config.get("keep_days", 14), 3650)
        preview = positive(config.get("preview_days", 30), 3650)
        cutoff = now - min(preview, keep) * 86400
        for row in self.db.execute(
            "SELECT info FROM jobs WHERE created<? AND state NOT IN (?,?,?,?,?)",
            (cutoff, *ACTIVE),
        ).fetchall():
            job = json.loads(row[0])
            changed = False
            for item in job["files"]:
                if item["ref"] in protected:
                    continue
                for small, days, flag in (
                    (False, keep, "expired"),
                    (True, preview, "preview_expired"),
                ):
                    if now - job["created"] > days * 86400 and not item.get(flag):
                        self.file(item, small).unlink(missing_ok=True)
                        item[flag] = True
                        changed = True
            if changed:
                self.update(job)
