"""文案渲染测试。"""

import base64
import json

from lib.client import AdminStats, DailyVisitors, FeedbackDetail, FeedbackItem, LiveStats
from lib.format import (
    fmt_count,
    fmt_time,
    format_feedback_detail,
    format_feedback_list,
    format_feedback_push,
    format_stats,
    format_status_report,
    status_label,
    view_link,
)


def test_fmt_count_unknown_dash():
    assert fmt_count(None) == "—"
    assert fmt_count(0) == "0"


def test_status_label_known_and_passthrough():
    assert status_label("submitted") == "已收到，正在确认细节"
    assert status_label("weird") == "weird"
    assert status_label("") == "未知"


def test_format_stats_is_markdown():
    live = LiveStats(online=26, mp=8)
    stats = AdminStats(total=1024, verified=998, new_24h=6, pending=3)
    visitors = DailyVisitors(current=128, previous=90)

    text = format_stats(live, stats, visitors, prefix="网上桂林")
    lines = text.splitlines()
    assert lines[0] == "网上桂林"
    assert lines[1] == "**网上桂林 · 实时数据**"
    assert "- **联机在线**：8 人" in text
    assert "- **全站在线**：26 人" in text
    # 括号解释已按需求移除，聊天里只留数字
    assert "联机服已进入" not in text
    assert "分钟内活跃" not in text
    assert "- **今日访客**：128 人" in text
    assert "- **用户总数**：1024 人" in text
    assert "24 小时新增 6 人" in text
    assert "待处理反馈 3 条" in text
    assert text.rstrip().splitlines()[-1].startswith("> 数据时间 ")


def test_format_stats_without_prefix_starts_with_heading():
    text = format_stats(LiveStats(online=1, mp=1), None, None, prefix="")
    assert text.startswith("**网上桂林 · 实时数据**")


def test_format_stats_without_admin_data():
    text = format_stats(LiveStats(online=1, mp=0), None, None)
    assert "- **联机在线**：0 人" in text
    assert "- **今日访客**：— 人" in text
    assert "- **用户总数**：— 人" in text
    # 后台不可用时不出现「待处理反馈」这类后台字段
    assert "待处理反馈" not in text


def test_format_feedback_push_truncates_body_and_shows_meta():
    item = FeedbackItem(
        id="2ca8d7dc-d24c",
        kind="其他",
        title="游戏没声音",
        body="很" * 400,
        status="submitted",
        submitted_at=1795498520,
        nickname="漓江访客",
    )
    text = format_feedback_push(item, max_chars=50, prefix="网上桂林")
    assert "**新的用户反馈 · 其他**" in text
    # 表格而不是列表：飞书只有在文本含 Markdown 表格时才走 post（能渲染），否则降级 text。
    assert "| 项目 | 内容 |" in text
    assert "| --- | --- |" in text
    assert "| 标题 | 游戏没声音 |" in text
    assert "| 内容 |" in text and text.count("很") <= 51
    assert "漓江访客" in text
    assert "已收到，正在确认细节" in text
    assert "| 编号 | 2ca8d7dc-d24c |" in text


def test_format_feedback_list_is_table_newest_first():
    """仍然是表格，但按提交时间从新到旧排（站点返回的是从旧到新）。"""
    items = [
        FeedbackItem(
            id=f"id{i}",
            kind="其他",
            title=f"标题{i}",
            status="submitted",
            submitted_at=1795498520 + i,  # i 越大越新
            nickname=f"用户{i}",
            uid=f"uid{i}",
        )
        for i in range(3)
    ]
    text = format_feedback_list(items, limit=2)
    lines = text.splitlines()
    assert "**待处理反馈**" in text
    assert "共 **3** 条" in text
    assert "从新到旧" in text

    header = next(line for line in lines if line.startswith("| 编号"))
    assert "| 用户 ID" in header
    assert "| 标题" in header
    rows = [line for line in lines if line.startswith("|")]
    assert len(rows) == 4  # 表头 + 分隔 + 2 行
    assert "标题2" in rows[2]   # 最新的排第一行
    assert "标题1" in rows[3]
    assert "标题0" not in text
    assert "还有 1 条未显示" in text

    # 表格中间不能有空行：飞书按空行切段，切了表就散了
    first = lines.index(rows[0])
    assert all(lines[i].startswith("|") for i in range(first, first + len(rows)))


def test_feedback_table_has_nickname_and_uid():
    item = FeedbackItem(
        id="x", kind="其他", title="标题", status="submitted",
        submitted_at=1795498520, nickname="小明", uid="625545c2",
    )
    text = format_feedback_list([item])
    rows = [line for line in text.splitlines() if line.startswith("|")]
    row = rows[2]  # 表头、分隔行之后的第一行数据
    assert "小明" in row
    assert "625545c2" in row


def test_feedback_table_escapes_pipes_and_truncates_uid():
    long_title = "很长" * 40
    item = FeedbackItem(
        id="x", kind="其他", title=f"含|竖线{long_title}", status="submitted",
        submitted_at=1795498520, nickname="人", uid="u" * 40,
    )
    text = format_feedback_list([item])
    row = next(line for line in text.splitlines() if "含／竖线" in line)
    assert row.count("|") == 8  # 7 列 = 8 个竖线，单元格内的竖线已替换
    assert "／" in row
    assert "…" in row


def test_feedback_table_shows_short_id_first_column():
    """表格第一列是编号前 8 位，详情命令靠它定位记录。"""
    item = FeedbackItem(
        id="290968e6-ff08-408f-8a60-57a7b926bd00", kind="其他", title="标题",
        status="submitted", submitted_at=1795498520, nickname="人", uid="1",
    )
    text = format_feedback_list([item])
    rows = [line for line in text.splitlines() if line.startswith("|")]
    assert rows[2].startswith("| 290968e6 ")
    assert "290968e6-ff08" not in text  # 完整 UUID 不铺进表格
    assert "/反馈列表 <编号>" in text  # 提示怎么查详情


def test_format_feedback_detail_renders_all_sections():
    detail = FeedbackDetail(
        id="290968e6-ff08-408f-8a60-57a7b926bd00",
        kind="游戏 bug",
        title="按 F 没反应",
        body="f键没有反应",
        status="need_info",
        submitted_at=1795498520,
        updated_at=1795498600,
        nickname="小明",
        uid="625545c2",
        lat=25.282548,
        lon=110.279689,
        landmark_id="jiefang_bridge",
        multica_issue="01a2118e-f2cf-7d5c-8c60-3952dbd7aa46",
        has_view_shot=True,
        photos=[{"n": 1, "mime": "image/jpeg", "bytes": 100}],
        events=[
            {"status": "submitted", "message": "已提交，等待处理", "created_at": 1795498520},
            {"status": "need_info", "message": "截图看不清", "created_at": 1795498600},
        ],
        messages=[
            {"author_kind": "agent", "author_name": "协调人", "body": "麻烦补一张图", "created_at": 1795498600}
        ],
        view={"mode": "walk", "x": 1, "y": 2, "z": 3, "yaw": 90, "diagnostic": {"big": "x" * 500}},
    )
    text = format_feedback_detail(detail, base_url="https://glol.rcpd.cc")
    assert "**反馈详情**" in text
    assert "| 编号 | 290968e6-ff08-408f-8a60-57a7b926bd00 |" in text
    assert "按 F 没反应" in text
    assert "游戏 bug" in text
    assert "需要补充信息" in text
    assert "625545c2" in text
    assert "25.282548, 110.279689" in text
    assert "jiefang_bridge" in text
    assert "01a2118e-f2cf-7d5c-8c60-3952dbd7aa46" in text
    assert "照片 1 张" in text
    assert "**正文**" in text and "f键没有反应" in text
    assert "**时间线**" in text and "截图看不清" in text
    assert "**对话**" in text and "麻烦补一张图" in text
    assert "https://glol.rcpd.cc/?view=" in text
    # 表格必须连续，中间不能夹空行（飞书按空行切段）
    lines = text.splitlines()
    table = [i for i, line in enumerate(lines) if line.startswith("|")]
    assert table == list(range(table[0], table[0] + len(table)))


def test_format_feedback_detail_omits_missing_fields():
    detail = FeedbackDetail(id="abc12345", title="只有标题", status="submitted")
    text = format_feedback_detail(detail)
    assert "| 坐标 |" not in text
    assert "| 工单 |" not in text
    assert "**正文**" not in text
    assert "**时间线**" not in text
    assert "视角截图无" in text


def test_view_link_is_base64url_without_padding():
    link = view_link("https://glol.rcpd.cc", {"x": 1, "z": 2, "yaw": 90})
    assert link.startswith("https://glol.rcpd.cc/?view=")
    token = link.split("view=", 1)[1]
    assert "=" not in token and "+" not in token and "/" not in token
    decoded = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    assert decoded == {"x": 1, "z": 2, "yaw": 90}


def test_view_link_empty_without_view():
    assert view_link("https://glol.rcpd.cc", {}) == ""
    assert view_link("https://glol.rcpd.cc", {"diagnostic": {}}) == ""


def test_format_feedback_list_empty():
    assert "反馈队列是空的" in format_feedback_list([])


def test_format_status_report():
    text = format_status_report(
        live_ok=True, admin_ready=False, bridge_ready=True,
        push_targets=2, poll_seconds=120, pushed=4, prefix="网上桂林",
    )
    assert "- **公开接口**：正常" in text
    assert "- **管理员账号**：未配置" in text
    assert "- **反馈令牌**：已配置" in text
    assert "- **推送目标**：2 个会话" in text
    assert "- **已推送记录**：4 条" in text


def test_fmt_time_is_beijing():
    # 1795498520 = 2026-11-24 13:35:20 UTC+8
    assert fmt_time(1795498520) == "11-24 13:35"
    assert fmt_time(None) == ""
