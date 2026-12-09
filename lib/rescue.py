"""捞人（位置复原）的站点客户端。

调的是联机服的三条**新增**接口（不改动任何既有站点接口）：

* ``POST /admin/rescue/apply``   —— 管理员在运营群发 ``/捞人 <用户名> <分钟>``
* ``GET  /admin/rescue/pending`` —— 拉取玩家自助申请，推成审批卡
* ``POST /admin/rescue/decide``  —— 审批结果回写

鉴权用 ``x-admin-token``（与 ``/admin/bans``、``/admin/bus`` 同一套），
不是站点的管理员 Cookie 会话。

所有方法失败时抛 :class:`RescueError`，由调用方决定怎么给群里回话。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import aiohttp

from .config import GlolConfig

# 与联机服 rescue-service.mjs 的 limits 保持一致。
MIN_MINUTES = 1
MAX_MINUTES = 30


class RescueError(Exception):
    """捞人接口调用失败。

    Attributes:
        code: 机器可读的错误码（``not_online``、``bad_minutes``、``http_403`` 等）。
        detail: 给日志看的简短说明。
        payload: 服务端返回的原始体，便于把 candidates 之类的字段透给用户。
    """

    def __init__(self, code: str, detail: str = "", payload: Optional[Dict[str, Any]] = None):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.payload = payload or {}


@dataclass(frozen=True)
class RescueResult:
    """一次成功捞人的结果。"""

    player_name: str
    minutes: int
    effective_minutes: float
    moved: Dict[str, float]
    by: str
    #: 服务端是按 uid 还是按名字命中的（纯数字昵称会退回按名字）。
    matched_by: str = "name"
    #: 这次是「回家」（送回出生点）而不是回退 N 分钟。
    home: bool = False


@dataclass(frozen=True)
class PendingRequest:
    """一条待审批的玩家复原申请。"""

    id: str
    player_name: str
    minutes: int
    effective_minutes: float
    target: Dict[str, float]
    current: Dict[str, float]
    requested_at: int

    @property
    def age_seconds(self) -> int:
        import time

        return max(0, int(time.time() - self.requested_at / 1000))


def parse_identifier(text: str) -> tuple[str, Optional[str]]:
    """把 /捞人 的目标参数拆成（名字, UID）。

    纯数字按 UID 走——重名时昵称会撞，UID 不会；服务端在 UID 没命中时会退回按名字找，
    所以玩家真的叫「12345」也捞得到。带空格的名字原样保留。
    """
    wanted = str(text or "").strip()
    if not wanted:
        return "", None
    if wanted.isdigit():
        return wanted, wanted
    return wanted, None


#: 「回家」指令的几种写法：玩家卡住时往往连一分钟历史都没有，只能直接送回去。
HOME_WORDS = frozenset({"回家", "home", "HOME", "Home", "回城", "家"})


def parse_minutes(raw: Any) -> int:
    """把命令行里的分钟数解析成 1..30 的整数。

    只接受纯数字：``/捞人 Waffing 5.5`` 这种按四舍五入会得到 6，
    和用户打出来的数字对不上，事后核对审计也说不清，不如直接拒绝。

    Raises:
        RescueError: 不是整数或越界。
    """
    text = str(raw if raw is not None else "").strip()
    if not text.isdigit():
        raise RescueError("bad_minutes", f"不是整数：{text!r}")
    value = int(text)
    if value < MIN_MINUTES or value > MAX_MINUTES:
        raise RescueError("bad_minutes", f"超出 {MIN_MINUTES}-{MAX_MINUTES}：{value}")
    return value


class RescueClient:
    """捞人接口客户端。

    Args:
        config: 插件配置；取 ``base_url`` 作站点根、``rt_admin_token`` 作鉴权。
        timeout_seconds: 单次请求超时。
    """

    def __init__(self, config: GlolConfig, timeout_seconds: float = 10.0):
        self.config = config
        self.timeout = aiohttp.ClientTimeout(total=timeout_seconds)

    @property
    def origin(self) -> str:
        return (self.config.base_url or "").rstrip("/")

    def _headers(self) -> Dict[str, str]:
        token = str(self.config.rt_admin_token or "").strip()
        if not token:
            raise RescueError("no_token", "未配置联机服令牌")
        return {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "x-admin-token": token,
        }

    async def _call(self, method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = f"{self.origin}{path}"
        headers = self._headers()
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.request(method, url, headers=headers, json=body) as response:
                    try:
                        payload = await response.json(content_type=None)
                    except ValueError:
                        payload = None

                    if response.status == 403:
                        raise RescueError("forbidden", "联机服令牌无效", payload)
                    if payload is None:
                        raise RescueError(f"http_{response.status}", f"{method} {path} 返回非 JSON")
                    if not payload.get("ok", False):
                        error = str(payload.get("error") or f"http_{response.status}")
                        raise RescueError(error, str(payload.get("detail") or ""), payload)
                    return payload
        except aiohttp.ClientError as exc:
            raise RescueError("network", f"{method} {path}: {exc}") from exc
        except TimeoutError as exc:
            raise RescueError("timeout", str(exc)) from exc

    # ------------------------------------------------------------------
    async def apply(
        self,
        name: str,
        minutes: int,
        by: str,
        uid: Optional[str] = None,
        home: bool = False,
    ) -> RescueResult:
        """管理员直接捞人，目标可以是用户名或 UID；``home=True`` 直接送回出生点。

        Raises:
            RescueError: ``not_online`` / ``no_history`` / ``ambiguous`` / ``bad_minutes`` 等。
        """
        body: Dict[str, Any] = {"name": name, "minutes": minutes, "by": by}
        if uid:
            body["uid"] = uid
        if home:
            body["home"] = True
        payload = await self._call("POST", "/admin/rescue/apply", body)
        audit = payload.get("audit") or {}
        return RescueResult(
            player_name=str(audit.get("playerName") or name),
            minutes=int(audit.get("minutes") or minutes),
            effective_minutes=float(payload.get("effectiveMinutes") or minutes),
            moved=payload.get("moved") or {},
            by=str(audit.get("by") or by),
            matched_by=str(payload.get("matchedBy") or "name"),
            home=bool(payload.get("home")),
        )

    async def pending(self) -> List[PendingRequest]:
        """拉取待审批申请。"""
        payload = await self._call("GET", "/admin/rescue/pending")
        items: List[PendingRequest] = []
        for row in payload.get("items") or []:
            if not isinstance(row, dict):
                continue
            request_id = str(row.get("id") or "")
            if not request_id:
                continue
            items.append(
                PendingRequest(
                    id=request_id,
                    player_name=str(row.get("playerName") or ""),
                    minutes=int(row.get("minutes") or 0),
                    effective_minutes=float(row.get("effectiveMinutes") or 0),
                    target=row.get("target") or {},
                    current=row.get("currentAt") or {},
                    requested_at=int(row.get("requestedAt") or 0),
                )
            )
        return items

    async def decide(self, request_id: str, approve: bool, by: str) -> Dict[str, Any]:
        """审批一条申请。

        Raises:
            RescueError: ``not_found`` / ``expired`` / ``not_online`` 等。
        """
        return await self._call(
            "POST", "/admin/rescue/decide", {"id": request_id, "approve": approve, "by": by}
        )
