"""消息文案：把站点数据渲染成群聊里读得懂的一段 Markdown。

所有函数都是纯函数，返回字符串、不碰 AstrBot 对象。AstrBot 会并发派发事件，
把文案挂在实例属性上会被另一个会话读到，所以一律由调用方接收返回值。

输出统一为 Markdown（`**加粗**`、`—` 表示未知）。Discord / 飞书 / Telegram 原生渲染；
QQ 会把星号当普通字符显示，这是可接受的取舍——需求就是全站统一 Markdown。
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import List, Optional

from .client import AdminStats, DailyVisitors, FeedbackDetail, FeedbackItem, LiveStats
from .competitor import LIUZHOU_SITE_NAME, SITE_NAME, LiuzhouPopulation, NanningPopulation

BEIJING = timezone(timedelta(hours=8))
DASH = "—"

# 反馈状态的中文说明与站点 lib/feedback-contract.ts 的 labels 保持一致。
STATUS_LABELS = {
    "draft": "草稿",
    "submitted": "已收到，正在确认细节",
    "approved": "已开始 AI 制作",
    "queued": "已进入建模队列",
    "modelling": "AI 建模中",
    "reviewing": "审核中",
    "live": "已上线",
    "resolved": "已处理",
    "need_info": "需要补充信息",
    "rejected": "未采纳",
    "duplicate": "与已有反馈重复",
    "unbanned": "已核实并解除限制",
    "upheld": "已核实，维持原判",
}


def fmt_count(value: Optional[int]) -> str:
    """计数展示：未知显示 ``—``。"""
    return DASH if value is None else str(value)


def status_label(status: str) -> str:
    """反馈状态转中文；未收录的状态原样返回。"""
    return STATUS_LABELS.get(status, status or "未知")


def fmt_time(timestamp: Optional[int]) -> str:
    """时间戳转北京时间 ``MM-DD HH:MM``。"""
    if not timestamp:
        return ""
    try:
        return datetime.fromtimestamp(int(timestamp), tz=BEIJING).strftime("%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _now_text() -> str:
    """当前北京时间，精确到分钟。"""
    return "数据时间 " + datetime.now(tz=BEIJING).strftime("%m-%d %H:%M")


def _header(prefix: str, title: str) -> List[str]:
    """统一标题块：可选前缀 + 加粗标题。"""
    lines: List[str] = []
    if prefix:
        lines.append(prefix)
    lines.append(f"**{title}**")
    return lines


def format_stats(
    live: Optional[LiveStats],
    stats: Optional[AdminStats],
    visitors: Optional[DailyVisitors],
    prefix: str = "",
) -> str:
    """渲染一份数据总览（Markdown）。

    Args:
        live: ``/api/live`` 的结果；取不到时传 None，对应行显示 ``—``。
        stats: 后台统计；未配置管理员账号时为 None。
        visitors: 今日访客；未配置管理员账号时为 None。
        prefix: 首行前缀，留空则直接以标题开头。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header(prefix, "网上桂林 · 实时数据")

    # 联机在线人数是首页「联机模式」卡的真值；全站在线是 5 分钟活跃会话。
    # 两个口径的区别写进 README 与配置说明即可，聊天里只留数字，读者不需要括号解释。
    mp = live.mp if live else None
    online = live.online if live else None
    lines.append(f"- **联机在线**：{fmt_count(mp)} 人")
    lines.append(f"- **全站在线**：{fmt_count(online)} 人")
    lines.append(f"- **今日访客**：{fmt_count(visitors.current if visitors else None)} 人")
    lines.append(f"- **用户总数**：{fmt_count(stats.total if stats else None)} 人")

    extras: List[str] = []
    if stats and stats.new_24h is not None:
        extras.append(f"24 小时新增 {fmt_count(stats.new_24h)} 人")
    if stats and stats.pending is not None:
        extras.append(f"待处理反馈 {fmt_count(stats.pending)} 条")
    if extras:
        lines.append("")
        lines.append(" · ".join(extras))

    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


def format_feedback_push(item: FeedbackItem, max_chars: int = 300, prefix: str = "") -> str:
    """渲染一条反馈推送（Markdown）。

    Args:
        item: 反馈记录。
        max_chars: 正文最多展示多少字符，超出截断并加省略号。
        prefix: 首行前缀。

    Returns:
        多行 Markdown 文本。
    """
    body = " ".join((item.body or "").split())
    if max_chars > 0 and len(body) > max_chars:
        body = body[:max_chars].rstrip() + "…"

    lines = _header(prefix, f"新的用户反馈 · {item.kind or '未分类'}")
    lines.append("")
    # 用表格而不是列表：飞书适配器只在文本含 Markdown 表格（或 @）时才发 post，
    # 否则降级成 text —— 星号会原样显示、不渲染。表格让飞书和 QQ 都走富文本通路。
    # 整表连续输出，中间不留空行：飞书按空行切段，空行会把表拆散。
    lines.append("| 项目 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 标题 | {_cell(item.title or '（无标题）', 60)} |")
    if body:
        lines.append(f"| 内容 | {_cell(body, max_chars if max_chars > 0 else 300)} |")
    lines.append(f"| 用户名 | {_cell(item.nickname or DASH, 20)} |")
    if item.uid:
        lines.append(f"| 用户 ID | {_cell(item.uid, 20)} |")
    meta: List[str] = []
    stamp = fmt_time(item.submitted_at)
    if stamp:
        meta.append(f"时间 {stamp}")
    meta.append(f"状态 {status_label(item.status)}")
    lines.append(f"| 记录 | {_cell(' · '.join(meta), 60)} |")
    lines.append(f"| 编号 | {_cell(item.id, 40)} |")
    return "\n".join(lines)


def format_feedback_list(items: List[FeedbackItem], limit: int = 40, prefix: str = "") -> str:
    """渲染反馈队列摘要（``/反馈列表`` 指令用），表格形式。

    **按提交时间从新到旧**排列，最新的排最前。

    表格在两端都能渲染：QQ 官方机器人走 Markdown 表格；飞书把 Plain 文本转成
    ``post`` 的 ``md`` 元素，官方文档说明该标签支持 CommonMark 0.31 + GFM，
    含表格。注意**表格中间不能出现空行**——飞书适配器按空行切段，一旦切开就
    会变成两个元素，表格会被拆散。这里整张表连续输出，正好满足。

    Args:
        items: 待处理反馈（顺序不限，这里自己按提交时间倒序）。
        limit: 最多展示几行。
        prefix: 首行前缀。

    Returns:
        多行 Markdown 文本。
    """
    ordered = _newest_first(items)
    lines = _header(prefix, "待处理反馈")
    if not ordered:
        lines.append("反馈队列是空的，暂时没有待处理记录。")
        return "\n".join(lines)

    shown = ordered[:limit]
    lines.append(f"共 **{len(ordered)}** 条，按提交时间从新到旧。")
    lines.append("")
    # 整表连续输出，中间不留空行（飞书 md 元素按空行切段，空行会把表拆开）。
    lines.append("| 编号 | 标题 | 类型 | 状态 | 提交人 | 用户 ID | 时间 |")
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for item in shown:
        lines.append(
            "| {code} | {title} | {kind} | {status} | {nick} | {uid} | {time} |".format(
                code=_short_id(item.id),
                title=_cell(item.title or "（无标题）", 18),
                kind=_cell(item.kind or DASH, 8),
                status=_cell(status_label(item.status), 10),
                nick=_cell(item.nickname or DASH, 10),
                uid=_cell(item.uid or DASH, 8),
                time=_cell(fmt_time(item.submitted_at) or DASH, 11),
            )
        )

    if len(ordered) > limit:
        lines.append("")
        lines.append(f"> 还有 {len(ordered) - limit} 条未显示。")
    lines.append("")
    lines.append("> 查详情：`/反馈列表 <编号>`，编号可只填前 8 位。")
    return "\n".join(lines)


def _short_id(feedback_id: str) -> str:
    """表格里只显示编号前 8 位：完整 UUID 会把整张表挤到没法看。"""
    text = str(feedback_id or "")
    return text[:8] if len(text) > 8 else (text or DASH)


def view_link(base_url: str, view: dict, limit: int = 1800) -> str:
    """把游戏视角压成站点的 ``?view=`` 深链（base64url，去掉 diagnostic）。

    站点 ``web/src/main.ts`` 用 ``atob`` 解这个参数，所以必须是 base64url 且不带
    ``=`` 补齐；和 bridge 生成 issue 深链的做法保持一致。

    Args:
        base_url: 站点根地址，如 ``https://glol.rcpd.cc``。
        view: 反馈详情里的 ``view`` 对象。
        limit: 编码后允许的最大长度，超长就不给链接（避免撑爆消息）。

    Returns:
        可直接点开的 URL；没有可用视角或编码过长时返回空串。
    """
    if not view or not isinstance(view, dict):
        return ""
    pose = {key: value for key, value in view.items() if key != "diagnostic"}
    if not pose:
        return ""
    try:
        raw = json.dumps(pose, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    except (TypeError, ValueError):
        return ""
    if len(token) > limit:
        return ""
    return f"{base_url.rstrip('/')}/?view={token}"


def format_feedback_detail(detail: FeedbackDetail, base_url: str = "", prefix: str = "") -> str:
    """渲染单条反馈的完整信息（``/反馈列表 <编号>`` 用）。

    结构：核心字段用表格（飞书只在含表格时才走 ``post`` 的 md 元素，否则整段
    降级成纯文本、星号原样显示），正文 / 时间线 / 对话各自成段。表格必须连续、
    中间不留空行，段落之间才留空行。

    Args:
        detail: 详情数据。
        base_url: 站点根地址，用于拼视角深链与截图直链。
        prefix: 首行前缀。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header(prefix, "反馈详情")
    lines.append("")
    lines.append("| 项目 | 内容 |")
    lines.append("| --- | --- |")
    lines.append(f"| 编号 | {_cell(detail.id, 40)} |")
    lines.append(f"| 标题 | {_cell(detail.title or '（无标题）', 60)} |")
    lines.append(f"| 类型 | {_cell(detail.kind or DASH, 20)} |")
    lines.append(f"| 状态 | {_cell(status_label(detail.status), 20)} |")
    lines.append(f"| 提交人 | {_cell(detail.nickname or DASH, 20)} |")
    if detail.uid:
        lines.append(f"| 用户 ID | {_cell(detail.uid, 20)} |")
    if detail.submitted_at:
        lines.append(f"| 提交时间 | {fmt_time(detail.submitted_at)} |")
    if detail.updated_at and detail.updated_at != detail.submitted_at:
        lines.append(f"| 最近更新 | {fmt_time(detail.updated_at)} |")
    if detail.lat is not None and detail.lon is not None:
        lines.append(f"| 坐标 | {detail.lat:.6f}, {detail.lon:.6f} |")
    if detail.landmark_id:
        lines.append(f"| 地标 | {_cell(detail.landmark_id, 40)} |")
    extras: List[str] = []
    if detail.photos:
        extras.append(f"照片 {len(detail.photos)} 张")
    extras.append("视角截图有" if detail.has_view_shot else "视角截图无")
    if detail.has_replay:
        extras.append("含操作录像")
    lines.append(f"| 附件 | {_cell(' · '.join(extras), 60)} |")
    if detail.multica_issue:
        lines.append(
            "| 工单 | {0} |".format(
                _cell(
                    f"https://multica.ai/idoknow/issues/{detail.multica_issue}",
                    100,
                )
            )
        )
    if detail.pr_url:
        lines.append(f"| PR | {_cell(detail.pr_url, 100)} |")
    link = view_link(base_url, detail.view)
    if link:
        lines.append(f"| 游戏视角 | {link} |")

    if detail.body and detail.body.strip():
        lines.append("")
        lines.append("**正文**")
        body = detail.body.strip()
        if len(body) > 900:
            body = body[:900].rstrip() + "…"
        lines.extend(body.splitlines() or [DASH])

    if detail.events:
        lines.append("")
        lines.append("**时间线**")
        for event in detail.events[-12:]:
            stamp = fmt_time(event.get("created_at")) or DASH
            note = _cell(event.get("message") or "", 90)
            lines.append(f"- {stamp} {status_label(str(event.get('status') or ''))} · {note}")

    if detail.messages:
        lines.append("")
        lines.append("**对话**")
        for message in detail.messages[-8:]:
            who = str(message.get("author_name") or DASH)
            stamp = fmt_time(message.get("created_at")) or DASH
            body = " ".join(str(message.get("body") or "").split())
            if len(body) > 240:
                body = body[:240].rstrip() + "…"
            lines.append(f"- {stamp} **{who}**：{body or DASH}")

    return "\n".join(lines)


def _newest_first(items: List[FeedbackItem]) -> List[FeedbackItem]:
    """按提交时间倒序；没有时间的排最后，避免它们顶掉新的。"""
    return sorted(items, key=lambda item: item.submitted_at or 0, reverse=True)


def _short(text: str, limit: int) -> str:
    """超长就截断，避免 UID 把整行挤爆。"""
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cell(text: str, limit: int) -> str:
    """把单元格内容压成一行并截断，避免竖线破坏表格结构。"""
    flat = " ".join(str(text or "").split()).replace("|", "／")
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip() + "…"
    return flat or DASH


def format_status_report(
    *,
    live_ok: bool,
    admin_ready: bool,
    bridge_ready: bool,
    push_targets: int,
    poll_seconds: int,
    pushed: int,
    prefix: str = "",
) -> str:
    """``/桂林状态`` 的自检文案（Markdown）。"""
    lines = _header(prefix, "网上桂林插件状态")
    lines.append(f"- **公开接口**：{'正常' if live_ok else '异常'}")
    lines.append(
        "- **管理员账号**："
        + ("已配置" if admin_ready else f"未配置（今日访客/用户总数不可用）")
    )
    lines.append(
        "- **反馈令牌**："
        + ("已配置" if bridge_ready else "未配置（自动反馈推送关闭）")
    )
    lines.append(f"- **推送目标**：{push_targets} 个会话")
    lines.append(
        "- **轮询间隔**："
        + (f"{poll_seconds} 秒" if poll_seconds else "关闭（仅手动 /反馈列表）")
    )
    lines.append(f"- **已推送记录**：{pushed} 条")
    return "\n".join(lines)


def format_competitor(
    population: Optional[NanningPopulation],
    comparisons: Optional[List[tuple]] = None,
    error: str = "",
) -> str:
    """渲染南宁 Online 实时人数（Markdown）。

    Args:
        population: 采样结果；取不到时传 None。
        comparisons: 追加的对比行 ``[(标签, 值)]``，例如与本站联机的差额。
        error: 取数失败时的简短原因，展示在文末提示里。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header("", f"{SITE_NAME} · 实时人数")

    if population is None:
        lines.append("- **状态**：暂时取不到数据")
        if error:
            lines.append(f"> 错误：`{error}`")
        return "\n".join(lines)

    # maxPlayers 只用来算上座率，不直接展示：容量是运营口径，群里读者只关心人数。
    online_suffix = ""
    ratio = population.fill_ratio
    if ratio is not None:
        online_suffix = f"（上座 {ratio * 100:.0f}%）"

    lines.append(f"- **联机在线**：{fmt_count(population.online)} 人{online_suffix}")
    lines.append(f"- **单机模式**：{fmt_count(population.solo)} 人")
    lines.append(f"- **合计**：{fmt_count(population.total)} 人")

    if comparisons:
        lines.append("")
        for label, value in comparisons:
            lines.append(f"- **{label}**：{value}")

    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


def format_population_comparison(
    nanning: Optional[NanningPopulation] = None,
    liuzhou: Optional[LiuzhouPopulation] = None,
    nanning_error: str = "",
    liuzhou_error: str = "",
    glol: Optional[LiveStats] = None,
    glol_error: str = "",
) -> str:
    """渲染友商与自家的实时人数（Markdown），网上桂林在上、南宁与柳州在下。

    三个站点各自独立降级：一边挂了只影响它自己那一段，另一边的数字照常显示，
    不会因为一个接口超时就把整条消息变成「取不到数据」。

    Args:
        nanning: 南宁采样结果；取不到时传 None。
        liuzhou: 柳州采样结果；取不到时传 None。
        nanning_error: 南宁取数失败的简短原因。
        liuzhou_error: 柳州取数失败的简短原因。
        glol: 自家 /api/live 采样结果；取不到时传 None。
        glol_error: 自家取数失败的简短原因。

    Returns:
        多行 Markdown 文本。
    """
    lines = _header("", "在线人数对比")
    # 既没数据也没错误码 = 调用方根本没查自家（老调用方）；那时整段省略，
    # 不要凭空印一句「取不到数据」假装查询过。
    if glol is not None or glol_error:
        lines.append("")
        lines.extend(_glol_block(glol, glol_error))
    lines.append("")
    lines.extend(_nanning_block(nanning, nanning_error))
    lines.append("")
    lines.extend(_liuzhou_block(liuzhou, liuzhou_error))
    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


def _glol_block(stats: Optional[LiveStats], error: str) -> List[str]:
    """网上桂林一段：全站活跃 / 联机在线。

    ``/api/live`` 的口径是「5 分钟内活跃会话」与「已 join 联机服的玩家数」，
    比南宁的联机/单机拆分更粗，所以只展示这两项，不编造单机数。
    """
    lines = ["**网上桂林 · 实时人数**"]
    if stats is None:
        lines.append("- **状态**：暂时取不到数据")
        if error:
            lines.append(f"- **原因**：`{error}`")
        return lines

    if stats.online is None and stats.mp is None:
        lines.append("- **在线**：暂无数据")
        return lines
    if stats.online is not None:
        lines.append(f"- **在线**：{fmt_count(stats.online)} 人")
    if stats.mp is not None:
        lines.append(f"- **联机服**：{fmt_count(stats.mp)} 人")
    return lines


def _nanning_block(population: Optional[NanningPopulation], error: str) -> List[str]:
    """南宁 Online 一段：联机 / 单机 / 合计。"""
    lines = [f"**{SITE_NAME} · 实时人数**"]
    if population is None:
        lines.append("- **状态**：暂时取不到数据")
        if error:
            lines.append(f"- **原因**：`{error}`")
        return lines

    # maxPlayers 只用来算上座率，不直接展示：容量是运营口径，群里读者只关心人数。
    ratio = population.fill_ratio
    suffix = f"（上座 {ratio * 100:.0f}%）" if ratio is not None else ""
    lines.append(f"- **联机在线**：{fmt_count(population.online)} 人{suffix}")
    lines.append(f"- **单机模式**：{fmt_count(population.solo)} 人")
    lines.append(f"- **合计**：{fmt_count(population.total)} 人")
    return lines


def _liuzhou_block(population: Optional[LiuzhouPopulation], error: str) -> List[str]:
    """柳州 Online 一段。

    上游只有 ``onlineCount`` 一个数：**没有单机模式，也没有容量上限**，
    所以这里只有一行「在线」，不要套用南宁的三行（否则会出现两个 0 单机的假象）。
    """
    lines = [f"**{LIUZHOU_SITE_NAME} · 实时人数**"]
    if population is None:
        lines.append("- **状态**：暂时取不到数据")
        if error:
            lines.append(f"- **原因**：`{error}`")
        return lines

    lines.append(f"- **在线**：{fmt_count(population.online)} 人")
    if population.users is not None:
        lines.append(f"- **注册用户**：{fmt_count(population.users)} 人")
    return lines


def format_rescue_result(
    player_name: str,
    minutes: int,
    effective_minutes: float,
    moved: Optional[dict] = None,
    by: str = "",
    prefix: str = "",
) -> str:
    """渲染一次成功的捞人（Markdown）。"""
    lines = _header(prefix, "位置复原 · 成功")
    lines.append(f"- **玩家**：{player_name}")
    lines.append(f"- **回退**：{minutes} 分钟前")
    # 玩家刚上线、历史不足时，实际回溯会小于申请值，必须如实说明。
    if effective_minutes and abs(effective_minutes - minutes) >= 0.5:
        lines.append(f"- **实际回溯**：{effective_minutes:.1f} 分钟（历史不足）")
    if moved and "x" in moved and "z" in moved:
        lines.append(f"- **落点**：`{float(moved['x']):.0f}, {float(moved['z']):.0f}`")
    if by:
        lines.append(f"- **操作人**：{by}")
    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


def format_rescue_home(
    player_name: str,
    moved: Optional[dict] = None,
    by: str = "",
    prefix: str = "",
) -> str:
    """渲染一次「回家」：不说回退几分钟，说清楚送到了哪。"""
    lines = _header(prefix, "位置复原 · 已回家")
    lines.append(f"- **玩家**：{player_name}")
    lines.append("- **落点**：中心广场（联机出生点）")
    if moved and "x" in moved and "z" in moved:
        lines.append(f"- **坐标**：`{float(moved['x']):.0f}, {float(moved['z']):.0f}`")
    if by:
        lines.append(f"- **操作人**：{by}")
    lines.append("")
    lines.append(f"> {_now_text()}")
    return "\n".join(lines)


RESCUE_ERROR_TEXT = {
    "not_online": "玩家不在线，无法复原。",
    "no_history": "这名玩家还没有位置记录（刚进服不到一分钟），没法回退。",
    "no_token": "插件没有配置「联机服令牌」，捞人功能不可用。",
    "forbidden": "联机服令牌无效，请检查插件配置。",
    "network": "暂时连不上联机服，请稍后再试。",
    "timeout": "联机服响应超时，请稍后再试。",
    "expired": "这条申请已经超时失效了。",
    "not_found": "找不到这条申请（可能已被处理）。",
    "bad_minutes": "分钟数要填 {min}-{max} 之间的整数。",
}


def format_rescue_error(code: str, detail: str = "", candidates: Optional[List[str]] = None) -> str:
    """把错误码翻成群里能看懂的话。"""
    if code == "ambiguous" and candidates:
        listing = "、".join(candidates[:5])
        return "**有多个同名玩家**\n\n找到：{}\n\n请用更精确的用户名再试一次。".format(listing)
    text = RESCUE_ERROR_TEXT.get(code)
    if text is None:
        text = f"捞人失败：`{code}`" + (f"（{detail}）" if detail else "")
    else:
        text = text.replace("{min}", "1").replace("{max}", "30")
    return f"**捞人失败**\n\n{text}"


def format_rescue_request(request, prefix: str = "") -> str:
    """渲染一条玩家复原申请的审批卡（Markdown）。

    Args:
        request: ``lib.rescue.PendingRequest``
        prefix: 首行前缀。
    """
    lines = _header(prefix, "位置复原申请")
    lines.append(f"- **玩家**：{request.player_name}")
    lines.append(f"- **回退**：{request.minutes} 分钟前")
    if request.effective_minutes and abs(request.effective_minutes - request.minutes) >= 0.5:
        lines.append(f"- **实际回溯**：{request.effective_minutes:.1f} 分钟")
    cur = request.current or {}
    tgt = request.target or {}
    if "x" in cur and "z" in cur:
        lines.append(f"- **当前位置**：`{float(cur['x']):.0f}, {float(cur['z']):.0f}`")
    if "x" in tgt and "z" in tgt:
        lines.append(f"- **目标位置**：`{float(tgt['x']):.0f}, {float(tgt['z']):.0f}`")
    lines.append(f"- **已等待**：{request.age_seconds} 秒")
    return "\n".join(lines)


def format_enforcement(event: dict, prefix: str = "") -> str:
    """联机封禁/隔离事件 → 运营群文案。

    只带 uid、档位、原因、时长和记录号，**不带指纹**，
    避免把反作弊的判定细节扩散到群里。
    """
    if not isinstance(event, dict):
        return ""
    kind = str(event.get("kind") or "ban")
    if kind == "signal":
        # 设备/IP 信号不是封禁：没有时长、没有记录号，套用封禁模板会出现「时长 永久」这种误导
        return _format_signal(event, prefix)
    uid = event.get("uid")
    minutes = int(event.get("minutes") or 0)
    actor = str(event.get("actor") or "auto")
    by = {"auto": "自动", "protocol": "协议", "admin": "人工", "fp-bridge": "指纹桥接"}.get(actor, actor)
    record = str(event.get("recordId") or "")[:8]
    reason = str(event.get("reason") or "").strip()
    at = event.get("at")
    stamp = ""
    if isinstance(at, (int, float)) and at > 0:
        stamp = datetime.fromtimestamp(at / 1000).strftime("%m-%d %H:%M")
    title = "🚫 联机封禁" if kind == "ban" else f"⚠️ 联机处置（{kind}）"
    lines = [f"{prefix}{title} · {by}"]
    lines.append(f"玩家 UID  {uid if uid is not None else '未知'}")
    lines.append(f"时长  {'永久' if minutes <= 0 else f'{minutes} 分钟'}")
    if reason:
        lines.append(f"原因  {reason}")
    if event.get("tier"):
        lines.append(f"档位  {event['tier']}")
    if record:
        lines.append(f"记录  {record}")
    if stamp:
        lines.append(f"时间  {stamp}")
    return "\n".join(lines)


def _format_signal(event: dict, prefix: str = "") -> str:
    """观察类信号（设备多账号 / IP 新账号速率）：说清楚「没封」，不带封禁的时长和记录号。"""
    signal = str(event.get("signal") or "")
    uid = event.get("uid")
    at = event.get("at")
    stamp = ""
    if isinstance(at, (int, float)) and at > 0:
        stamp = datetime.fromtimestamp(at / 1000).strftime("%m-%d %H:%M")
    threshold = event.get("threshold")
    if signal == "multi_account":
        lines = [
            f"{prefix}🧭 设备多账号信号（观察，未封禁）",
            f"玩家 UID  {uid if uid is not None else '未知'}",
            f"设备近 30 天账号数  {event.get('accounts')}（阈值 {threshold}）",
            "处置  进入影子复核，不自动封禁",
        ]
    elif signal == "uid_churn":
        lines = [
            f"{prefix}🧭 IP 新账号速率信号（观察，未封禁）",
            f"玩家 UID  {uid if uid is not None else '未知'}",
            f"同 IP 一小时新账号  {event.get('count')}（阈值 {threshold}）",
            "处置  只记录观察，校园出口 NAT 下不自动封禁",
        ]
    else:
        lines = [f"{prefix}🧭 联机信号（{signal or '未知'}）", f"玩家 UID  {uid}"]
    if stamp:
        lines.append(f"时间  {stamp}")
    return "\n".join(lines)
