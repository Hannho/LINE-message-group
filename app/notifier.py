import os
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage

from app.database import SessionLocal
from app.models import MonitoredGroup, GroupMessageLog, AlertSettings


def _env_settings() -> dict:
    """從環境變數讀取預設設定"""
    try:
        timeout_min = max(1, int(os.getenv("NO_REPLY_TIMEOUT_MINUTES", "30")))
    except ValueError:
        timeout_min = 30
    try:
        interval_sec = max(10, int(os.getenv("CHECK_INTERVAL_SECONDS", "60")))
    except ValueError:
        interval_sec = 60
    try:
        smtp_port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError:
        smtp_port = 587
    use_ssl = os.getenv("SMTP_USE_SSL", "").strip().lower() in ("1", "true", "yes") or smtp_port == 465

    return {
        "lawyer_user_ids": os.getenv("LAWYER_USER_IDS", "").strip(),
        "timeout_minutes": timeout_min,
        "check_interval_seconds": interval_sec,
        "lawyer_email": os.getenv("LAWYER_EMAIL", "").strip(),
        "smtp_host": os.getenv("SMTP_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com",
        "smtp_port": smtp_port,
        "smtp_user": os.getenv("SMTP_USER", "").strip(),
        "smtp_password": os.getenv("SMTP_PASSWORD", "").strip(),
        "smtp_from": os.getenv("SMTP_FROM", "").strip(),
        "smtp_use_ssl": use_ssl,
    }


def get_effective_settings(db=None) -> dict:
    """取得目前生效設定（優先讀取資料庫 AlertSettings，未設定欄位回退 .env）"""
    defaults = _env_settings()
    row = None
    try:
        if db is not None:
            row = db.query(AlertSettings).filter(AlertSettings.id == 1).first()
        else:
            with SessionLocal() as session:
                row = session.query(AlertSettings).filter(AlertSettings.id == 1).first()
    except Exception:
        row = None

    if not row:
        return defaults

    return {
        "lawyer_user_ids": (row.lawyer_user_ids or "").strip(),
        "timeout_minutes": max(1, int(row.timeout_minutes or defaults["timeout_minutes"])),
        "check_interval_seconds": max(10, int(row.check_interval_seconds or defaults["check_interval_seconds"])),
        "lawyer_email": (row.lawyer_email or "").strip(),
        "smtp_host": (row.smtp_host or defaults["smtp_host"]).strip(),
        "smtp_port": int(row.smtp_port or defaults["smtp_port"]),
        "smtp_user": (row.smtp_user or "").strip(),
        "smtp_password": (row.smtp_password or defaults["smtp_password"]).strip(),
        "smtp_from": (row.smtp_from or "").strip(),
        "smtp_use_ssl": bool(row.smtp_use_ssl),
    }


def save_alert_settings(db, data: dict) -> AlertSettings:
    """儲存網頁後台設定至資料庫（若密碼欄位留空則保留原密碼）"""
    defaults = _env_settings()
    row = db.query(AlertSettings).filter(AlertSettings.id == 1).first()
    if not row:
        row = AlertSettings(id=1, **defaults)
        db.add(row)
        db.flush()

    if "lawyer_user_ids" in data:
        row.lawyer_user_ids = str(data["lawyer_user_ids"] or "").strip()
    if "timeout_minutes" in data:
        row.timeout_minutes = max(1, int(data["timeout_minutes"]))
    if "check_interval_seconds" in data:
        row.check_interval_seconds = max(10, int(data["check_interval_seconds"]))
    if "lawyer_email" in data:
        row.lawyer_email = str(data["lawyer_email"] or "").strip()
    if "smtp_host" in data:
        row.smtp_host = str(data["smtp_host"] or "smtp.gmail.com").strip()
    if "smtp_port" in data:
        row.smtp_port = int(data["smtp_port"])
    if "smtp_user" in data:
        row.smtp_user = str(data["smtp_user"] or "").strip()
    if data.get("smtp_password"):
        row.smtp_password = str(data["smtp_password"]).strip()
    if "smtp_from" in data:
        row.smtp_from = str(data["smtp_from"] or "").strip()
    if "smtp_use_ssl" in data:
        row.smtp_use_ssl = bool(data["smtp_use_ssl"])

    db.commit()
    db.refresh(row)
    return row


def get_lawyer_user_ids(db=None) -> set[str]:
    """取得律師/內部人員的 LINE User ID 集合"""
    raw = get_effective_settings(db)["lawyer_user_ids"]
    return {uid.strip() for uid in raw.split(",") if uid.strip()}


def get_timeout_minutes(db=None) -> int:
    """未回覆逾時門檻（分鐘），預設 30 分鐘"""
    return get_effective_settings(db)["timeout_minutes"]


def get_check_interval_seconds(db=None) -> int:
    """背景檢查間隔（秒），預設 60 秒"""
    return get_effective_settings(db)["check_interval_seconds"]


def _get_email_settings(db=None) -> dict:
    s = get_effective_settings(db)
    smtp_port = s["smtp_port"]
    use_ssl = bool(s["smtp_use_ssl"]) or smtp_port == 465
    recipients = [e.strip() for e in s["lawyer_email"].split(",") if e.strip()]
    return {
        "host": s["smtp_host"],
        "port": smtp_port,
        "user": s["smtp_user"],
        "password": s["smtp_password"],
        "from_addr": s["smtp_from"] or s["smtp_user"],
        "use_ssl": use_ssl,
        "recipients": recipients,
    }


def is_email_configured(db=None) -> bool:
    """檢查 SMTP 與律師收件信箱是否已完整設定"""
    cfg = _get_email_settings(db)
    return bool(cfg["host"] and cfg["user"] and cfg["password"] and cfg["recipients"])


def _send_smtp_message(cfg: dict, msg: EmailMessage) -> None:
    if cfg["use_ssl"]:
        with smtplib.SMTP_SSL(cfg["host"], cfg["port"], timeout=15) as server:
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)
    else:
        with smtplib.SMTP(cfg["host"], cfg["port"], timeout=15) as server:
            server.starttls()
            server.login(cfg["user"], cfg["password"])
            server.send_message(msg)


def send_test_email(db=None) -> None:
    """寄送測試信驗證 SMTP 與律師信箱設定"""
    cfg = _get_email_settings(db)
    if not (cfg["host"] and cfg["user"] and cfg["password"] and cfg["recipients"]):
        raise RuntimeError("SMTP 帳號、密碼或律師收件信箱尚未設定完整")

    msg = EmailMessage()
    msg["Subject"] = "[LINE 群組監聽系統] 測試通知信"
    msg["From"] = cfg["from_addr"]
    msg["To"] = ", ".join(cfg["recipients"])
    msg.set_content(
        "您好，這是一封來自「LINE 群組訊息監聽系統」的測試信。\n\n"
        "收到此信代表您的 SMTP 寄信伺服器與律師收件信箱皆已設定成功！"
    )
    _send_smtp_message(cfg, msg)


def _format_message_line(msg: GroupMessageLog) -> str:
    ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S") if msg.created_at else "-"
    sender = msg.sender_name or msg.sender_line_id or "未知成員"
    if msg.message_type == "TEXT":
        body = msg.content or ""
    elif msg.message_type == "IMAGE":
        body = f"[圖片] {msg.content or ''}"
    elif msg.message_type == "FILE":
        body = f"[檔案] {msg.content or ''}"
    else:
        body = f"[{msg.message_type}] {msg.content or ''}"
    return f"- [{ts}] {sender}: {body}"


def send_unreplied_alert_email(
    group: MonitoredGroup,
    recent_messages: list[GroupMessageLog],
    elapsed_minutes: int,
) -> None:
    """寄送群組逾時未回覆通知信至律師信箱"""
    cfg = _get_email_settings()
    if not (cfg["host"] and cfg["user"] and cfg["password"] and cfg["recipients"]):
        raise RuntimeError("SMTP 或 LAWYER_EMAIL 尚未設定完整，無法寄出通知信")

    group_label = group.group_name or group.group_id
    since_str = (
        group.pending_reply_since.strftime("%Y-%m-%d %H:%M:%S")
        if group.pending_reply_since
        else "-"
    )

    msg = EmailMessage()
    msg["Subject"] = f"[LINE 群組未回覆提醒] {group_label} 已超過 {elapsed_minutes} 分鐘未回覆"
    msg["From"] = cfg["from_addr"]
    msg["To"] = ", ".join(cfg["recipients"])

    lines = [
        "您好，系統偵測到以下 LINE 群組有成員發話後，律師／團隊人員超過設定時間尚未回覆：",
        "",
        f"群組名稱：{group_label}",
        f"群組 ID：{group.group_id}",
        f"等待回覆起算時間：{since_str}",
        f"已等待時間：約 {elapsed_minutes} 分鐘",
        "",
        "--- 等待回覆期間之群組訊息 ---",
    ]
    if recent_messages:
        lines.extend(_format_message_line(m) for m in recent_messages)
    else:
        lines.append(f"- {group.last_message_preview or '(無訊息內容)'}")

    lines.extend(["", "請盡快至 LINE 群組回覆，謝謝。"])
    msg.set_content("\n".join(lines))
    _send_smtp_message(cfg, msg)


def check_unreplied_groups_once(
    db_session_factory=SessionLocal,
    send_fn=send_unreplied_alert_email,
    now: datetime | None = None,
    timeout_minutes: int | None = None,
) -> int:
    """檢查所有 ACTIVE 群組是否逾時未回覆，符合條件者寄信通知"""
    current_time = now or datetime.now()
    sent_count = 0

    with db_session_factory() as db:
        threshold_minutes = timeout_minutes if timeout_minutes is not None else get_timeout_minutes(db)
        cutoff = current_time - timedelta(minutes=threshold_minutes)

        overdue_groups = (
            db.query(MonitoredGroup)
            .filter(
                MonitoredGroup.status == "ACTIVE",
                MonitoredGroup.pending_reply_since.isnot(None),
                MonitoredGroup.alert_sent_at.is_(None),
                MonitoredGroup.pending_reply_since <= cutoff,
            )
            .all()
        )

        for group in overdue_groups:
            elapsed_minutes = max(
                threshold_minutes,
                int((current_time - group.pending_reply_since).total_seconds() // 60),
            )
            recent_msgs = (
                db.query(GroupMessageLog)
                .filter(
                    GroupMessageLog.group_id == group.group_id,
                    GroupMessageLog.message_type != "SYSTEM",
                    GroupMessageLog.created_at >= group.pending_reply_since,
                )
                .order_by(GroupMessageLog.created_at.asc())
                .limit(10)
                .all()
            )
            try:
                send_fn(group, recent_msgs, elapsed_minutes)
                group.alert_sent_at = current_time
                db.commit()
                sent_count += 1
                print(f"[Alert Sent] 群組 {group.group_name} ({group.group_id}) 逾時 {elapsed_minutes} 分鐘，已寄信通知律師")
            except Exception as e:
                db.rollback()
                print(f"[Alert Email Error] 群組 {group.group_id} 寄信失敗: {e}")

    return sent_count
