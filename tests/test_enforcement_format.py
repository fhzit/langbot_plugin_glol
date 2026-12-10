from lib.format import format_enforcement


def test_signal_not_shown_as_permanent_ban():
    text = format_enforcement({"kind": "signal", "signal": "multi_account", "uid": 103397, "accounts": 3, "threshold": 3})
    assert "永久" not in text
    assert "未封禁" in text
    assert "103397" in text
    assert "3" in text


def test_uid_churn_signal():
    text = format_enforcement({"kind": "signal", "signal": "uid_churn", "uid": 1, "count": 9, "threshold": 8})
    assert "永久" not in text
    assert "9" in text
    assert "NAT" in text


def test_ban_still_shows_minutes():
    text = format_enforcement({"kind": "ban", "uid": 104383, "minutes": 10, "recordId": "abc123def456", "reason": "速度异常"})
    assert "10 分钟" in text
    assert "abc123de" in text
