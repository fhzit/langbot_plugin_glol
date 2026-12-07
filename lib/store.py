"""插件持久化状态：推送去重记录 + 群与机器人的对应关系。

LangBot 插件没有独立的「数据库」通道，后台任务也拿不到调用作用域的存储授权，
因此这里用插件目录下的 JSON 文件，随插件一起升级、一起备份。

只保存两类极小数据：

* ``pushed``：``{"<feedback_id>:<status>": 时间戳}``，用于避免同一反馈每轮刷群；
* ``targets``：``{"<group_id>": "<bot_uuid>"}``，记录哪个机器人服务哪个群。

不保存反馈正文、不保存用户信息。
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Dict, List, Optional


class StateStore:
    """插件状态文件（原子写入，损坏时按空状态起步）。"""

    def __init__(self, path: Optional[str] = None, limit: int = 2000):
        self.path = path
        self.limit = limit
        self._lock = threading.Lock()
        self._pushed: Dict[str, float] = {}
        # 每条 id:status 已推送过的最大状态版本号（webhook 的 seq），轮询路径不写。
        self._seqs: Dict[str, int] = {}
        self._targets: Dict[str, str] = {}
        self._loaded = False

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def load(self) -> None:
        """从磁盘载入；缺失或损坏时按空记录起步。"""
        if self._loaded:
            return
        self._loaded = True
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, ValueError):
            return
        if not isinstance(payload, dict):
            return

        pushed = payload.get("pushed")
        if isinstance(pushed, dict):
            for key, value in pushed.items():
                if isinstance(key, str) and isinstance(value, (int, float)):
                    # 旧版本把 seq 拼进键里（id:status:1733…）：迁移成 id:status，
                    # 并把那段数字当成已推送的版本号，升级后不会因为换了键又推一遍。
                    legacy_id, _, legacy_seq = key.rpartition(":")
                    if legacy_id and legacy_seq.isdigit() and legacy_id.count(":") == 1:
                        self._pushed[legacy_id] = float(value)
                        self._seqs[legacy_id] = max(self._seqs.get(legacy_id, 0), int(legacy_seq))
                        continue
                    self._pushed[key] = float(value)

        seqs = payload.get("seqs")
        if isinstance(seqs, dict):
            for key, value in seqs.items():
                if isinstance(key, str) and isinstance(value, (int, float)):
                    self._seqs[key] = max(self._seqs.get(key, 0), int(value))

        targets = payload.get("targets")
        if isinstance(targets, dict):
            for key, value in targets.items():
                if isinstance(key, str) and isinstance(value, str) and value:
                    self._targets[key] = value

    def save(self) -> None:
        """写回磁盘；失败只影响去重记忆，不影响推送本身。"""
        if not self.path:
            return
        with self._lock:
            directory = os.path.dirname(self.path)
            try:
                if directory:
                    os.makedirs(directory, exist_ok=True)
                tmp = f"{self.path}.tmp"
                with open(tmp, "w", encoding="utf-8") as handle:
                    json.dump(
                        {"version": 2, "pushed": self._pushed, "seqs": self._seqs, "targets": self._targets},
                        handle,
                        ensure_ascii=False,
                    )
                os.replace(tmp, self.path)
            except OSError:
                return

    # ------------------------------------------------------------------
    # 推送去重
    # ------------------------------------------------------------------

    @staticmethod
    def push_key(feedback_id: str, status: str, seq: int = 0) -> str:
        """去重键只看 ``id + status``，``seq`` 另行记录。

        以前把 ``seq`` 拼进键里（``id:status:seq``），带来的问题是**两条投递路径
        各写一套键**：webhook 带 seq 写 ``id:status:1733…``，轮询不带 seq 写
        ``id:status``，彼此查不到对方，于是同一条反馈 webhook 推一次、轮询再推一次。
        现在键固定为 ``id:status``，``seq`` 只用来判断「同一状态的第二次变化」是否
        比上次推过的更新，两路共用同一份记忆。
        """
        return f"{feedback_id}:{status}"

    def seen(self, feedback_id: str, status: str, seq: int = 0) -> bool:
        """该反馈的该状态（该版本）是否已经推送过。

        ``seq`` 为 0（轮询路径没有版本号）时只要求该状态推过一次；
        带 ``seq`` 时要严格大于已推送的版本，才能把「need_info 补充后再次 submitted」
        当成新记录再推一次。
        """
        self.load()
        key = self.push_key(feedback_id, status, seq)
        if key not in self._pushed:
            return False
        return seq <= 0 or self._seqs.get(key, 0) >= seq

    def claim(self, feedback_id: str, status: str, seq: int = 0) -> bool:
        """原子占位：抢到返回 True，已推送/已被另一路抢走返回 False。

        站点超时后会重试同一条 webhook，最快能在第一次投递还在发消息时就第二次
        打到插件。原先「先 seen() 再发送、发完才 mark()」在两步之间没有互斥，
        两次投递会双双通过检查，各发一遍群（线上重复推送的成因）。
        这里把检查与占位合成一个临界区：谁先占住谁发送，另一方直接跳过。
        """
        self.load()
        key = self.push_key(feedback_id, status, seq)
        with self._lock:
            if key in self._pushed and (seq <= 0 or self._seqs.get(key, 0) >= seq):
                return False
            self._pushed[key] = time.time()
            if seq > 0 and seq > self._seqs.get(key, 0):
                self._seqs[key] = seq
            return True

    def release(self, feedback_id: str, status: str, seq: int = 0) -> None:
        """发送失败时撤销占位，让下一轮还能再试。"""
        self.load()
        key = self.push_key(feedback_id, status, seq)
        with self._lock:
            self._pushed.pop(key, None)
            self._seqs.pop(key, None)

    def mark(self, feedback_id: str, status: str, at: Optional[float] = None, seq: int = 0) -> None:
        """记录一次推送（并记住已推送的最大版本号）。"""
        self.load()
        key = self.push_key(feedback_id, status, seq)
        with self._lock:
            self._pushed[key] = float(at if at is not None else time.time())
            if seq > 0 and seq > self._seqs.get(key, 0):
                self._seqs[key] = seq

    def seed(self, items: Any) -> None:
        """把一批 ``(id, status)`` 直接标记为已推送（首次运行避免历史刷屏）。"""
        self.load()
        now = time.time()
        for feedback_id, status in items:
            self._pushed[self.push_key(feedback_id, status)] = now
        self.prune()

    def prune(self) -> None:
        """超出上限时按时间淘汰最旧的记录。"""
        if len(self._pushed) <= self.limit:
            return
        ordered: List[tuple[str, float]] = sorted(self._pushed.items(), key=lambda item: item[1])
        for key, _ in ordered[: len(self._pushed) - self.limit]:
            self._pushed.pop(key, None)
            self._seqs.pop(key, None)

    # ------------------------------------------------------------------
    # 群 → 机器人
    # ------------------------------------------------------------------

    def remember_target(self, group_id: str, bot_uuid: str) -> bool:
        """记住某个群由哪个机器人服务；返回是否发生变化。

        群消息一定由某个机器人收到，那个机器人的 UUID 就是最可靠的推送通道，
        比在配置里猜适配器可靠得多。
        """
        self.load()
        group_id = str(group_id or "").strip()
        bot_uuid = str(bot_uuid or "").strip()
        if not group_id or not bot_uuid:
            return False
        if self._targets.get(group_id) == bot_uuid:
            return False
        self._targets[group_id] = bot_uuid
        return True

    def targets(self) -> Dict[str, str]:
        """当前记录的 ``群号 → 机器人 UUID`` 映射副本。"""
        self.load()
        return dict(self._targets)

    def bot_for(self, group_id: str) -> str:
        """取该群已知的机器人 UUID；未知返回空字符串。"""
        self.load()
        return self._targets.get(str(group_id or "").strip(), "")

    # ------------------------------------------------------------------
    # 查询
    # ------------------------------------------------------------------

    def __len__(self) -> int:
        self.load()
        return len(self._pushed)
