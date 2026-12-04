import os
import time
from datetime import datetime
from linebot.v3.messaging import ApiClient, MessagingApi, MessagingApiBlob
from app.models import MonitoredGroup, GroupMessageLog
from app.notifier import get_lawyer_user_ids

ALLOWED_GROUP_FILE_EXTENSIONS = {
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".txt", ".csv"
}

# 簡易發話者名稱快取 (避免每則訊息重複呼叫 LINE Profile API)
_SENDER_NAME_CACHE: dict[str, tuple[str, float]] = {}
_CACHE_TTL_SEC = 1800  # 30 分鐘


def _extract_source(event) -> tuple[str, str, str]:
    """解析來源類型、群組/聊天室 ID、發話者 User ID"""
    src = getattr(event, "source", None)
    if not src:
        return "", "", ""
    src_type = getattr(src, "type", "")
    user_id = getattr(src, "user_id", "") or ""
    if src_type == "group":
        return "group", getattr(src, "group_id", "") or "", user_id
    if src_type == "room":
        return "room", getattr(src, "room_id", "") or "", user_id
    return src_type, "", user_id


def _fetch_group_name(group_id: str, group_type: str, line_config) -> str:
    """嘗試向 LINE 取得群組名稱，失敗時回退預設名稱"""
    if group_type != "group" or not line_config or not line_config.access_token:
        return f"多人聊天室 ({group_id[:10]})" if group_type == "room" else f"群組 ({group_id[:10]})"
    try:
        with ApiClient(line_config) as api_client:
            api = MessagingApi(api_client)
            summary = api.get_group_summary(group_id)
            if summary and getattr(summary, "group_name", None):
                return summary.group_name
    except Exception:
        pass
    return f"群組 ({group_id[:10]})"


def _fetch_sender_name(group_id: str, group_type: str, user_id: str, line_config) -> str:
    """取得群組成員顯示名稱（含記憶體快取）"""
    if not user_id:
        return "未知成員"
    cache_key = f"{group_id}:{user_id}"
    now_ts = time.time()
    cached = _SENDER_NAME_CACHE.get(cache_key)
    if cached and (now_ts - cached[1]) < _CACHE_TTL_SEC:
        return cached[0]

    display_name = f"用戶 ({user_id[:8]})"
    if line_config and line_config.access_token:
        try:
            with ApiClient(line_config) as api_client:
                api = MessagingApi(api_client)
                if group_type == "group":
                    prof = api.get_group_member_profile(group_id, user_id)
                elif group_type == "room":
                    prof = api.get_room_member_profile(group_id, user_id)
                else:
                    prof = api.get_profile(user_id)
                if prof and getattr(prof, "display_name", None):
                    display_name = prof.display_name
        except Exception:
            pass

    _SENDER_NAME_CACHE[cache_key] = (display_name, now_ts)
    return display_name


def _ensure_group(db, group_id: str, group_type: str, line_config) -> MonitoredGroup:
    """確保群組主檔存在，若為新群組則自動建檔並抓取群組名稱"""
    group = db.query(MonitoredGroup).filter(MonitoredGroup.group_id == group_id).first()
    if not group:
        g_name = _fetch_group_name(group_id, group_type, line_config)
        group = MonitoredGroup(
            group_id=group_id,
            group_type=group_type,
            group_name=g_name,
            status="ACTIVE",
            message_count=0,
        )
        db.add(group)
        db.flush()
    elif group.status != "ACTIVE":
        group.status = "ACTIVE"
    return group


def _update_reply_tracking(
    group: MonitoredGroup,
    sender_line_id: str,
    now: datetime,
    lawyer_user_ids: set[str] | None = None,
) -> None:
    """根據發話者是否為律師/內部人員，更新群組等待回覆狀態"""
    lawyer_ids = lawyer_user_ids if lawyer_user_ids is not None else get_lawyer_user_ids()
    if sender_line_id and sender_line_id in lawyer_ids:
        group.pending_reply_since = None
        group.alert_sent_at = None
        group.last_lawyer_reply_at = now
    elif group.pending_reply_since is None:
        group.pending_reply_since = now


def handle_group_join(event, db, line_config) -> bool:
    """官方帳號被邀請加入群組時：靜默建檔並開始監聽（不主動發訊息打擾群組）"""
    src_type, group_id, _ = _extract_source(event)
    if not group_id:
        return False

    group = _ensure_group(db, group_id, src_type, line_config)
    now = datetime.now()
    group.last_message_at = now
    group.last_message_preview = "【系統】已加入群組並啟動靜默監聽"

    log = GroupMessageLog(
        group_id=group_id,
        sender_line_id="SYSTEM",
        sender_name="系統紀錄",
        message_type="SYSTEM",
        content="官方帳號已加入群組，開始靜默監聽訊息與檔案。",
        created_at=now,
    )
    db.add(log)
    db.commit()
    return True


def handle_group_leave(event, db) -> bool:
    """官方帳號退出或被移出群組時更新狀態"""
    _, group_id, _ = _extract_source(event)
    if not group_id:
        return False

    group = db.query(MonitoredGroup).filter(MonitoredGroup.group_id == group_id).first()
    if group:
        now = datetime.now()
        group.status = "LEFT"
        group.pending_reply_since = None
        group.alert_sent_at = None
        group.last_message_at = now
        group.last_message_preview = "【系統】已離開群組"
        db.add(GroupMessageLog(
            group_id=group_id,
            sender_line_id="SYSTEM",
            sender_name="系統紀錄",
            message_type="SYSTEM",
            content="官方帳號已離開此群組，停止監聽。",
            created_at=now,
        ))
        db.commit()
    return True


def handle_group_text(event, db, line_config, lawyer_user_ids: set[str] | None = None) -> bool:
    """監聽並儲存群組文字訊息"""
    src_type, group_id, user_id = _extract_source(event)
    if not group_id:
        return False

    text_in = (getattr(event.message, "text", "") or "").strip()
    msg_id = getattr(event.message, "id", None)

    group = _ensure_group(db, group_id, src_type, line_config)
    sender_name = _fetch_sender_name(group_id, src_type, user_id, line_config)
    now = datetime.now()

    db.add(GroupMessageLog(
        group_id=group_id,
        line_message_id=msg_id,
        sender_line_id=user_id,
        sender_name=sender_name,
        message_type="TEXT",
        content=text_in,
        created_at=now,
    ))

    group.message_count = (group.message_count or 0) + 1
    group.last_message_at = now
    group.last_message_preview = f"{sender_name}: {text_in[:100]}"
    _update_reply_tracking(group, user_id, now, lawyer_user_ids)
    db.commit()
    return True


def handle_group_image(
    event,
    db,
    line_config,
    upload_dir: str = "uploads",
    lawyer_user_ids: set[str] | None = None,
) -> bool:
    """監聽並下載儲存群組圖片訊息"""
    src_type, group_id, user_id = _extract_source(event)
    if not group_id:
        return False

    msg_id = event.message.id
    saved_name = f"group_img_{msg_id}.jpg"
    os.makedirs(upload_dir, exist_ok=True)
    local_fp = os.path.join(upload_dir, saved_name)

    try:
        with ApiClient(line_config) as api_client:
            blob_api = MessagingApiBlob(api_client)
            img_bytes = blob_api.get_message_content(msg_id)
        with open(local_fp, "wb") as f:
            f.write(img_bytes)
        file_size = len(img_bytes)
    except Exception as e:
        print(f"[Group Image Download Error] {e}")
        return False

    group = _ensure_group(db, group_id, src_type, line_config)
    sender_name = _fetch_sender_name(group_id, src_type, user_id, line_config)
    now = datetime.now()

    db.add(GroupMessageLog(
        group_id=group_id,
        line_message_id=msg_id,
        sender_line_id=user_id,
        sender_name=sender_name,
        message_type="IMAGE",
        content=saved_name,
        saved_filename=saved_name,
        file_size=file_size,
        created_at=now,
    ))

    group.message_count = (group.message_count or 0) + 1
    group.last_message_at = now
    group.last_message_preview = f"{sender_name}: [傳送了 1 張圖片]"
    _update_reply_tracking(group, user_id, now, lawyer_user_ids)
    db.commit()
    return True


def handle_group_file(
    event,
    db,
    line_config,
    upload_dir: str = "uploads",
    lawyer_user_ids: set[str] | None = None,
) -> bool:
    """監聽並下載儲存群組檔案（含安全副檔名白名單檢查）"""
    src_type, group_id, user_id = _extract_source(event)
    if not group_id:
        return False

    msg_id = event.message.id
    raw_fname = getattr(event.message, "file_name", "") or f"{msg_id}.pdf"
    orig_name = os.path.basename(raw_fname.strip())
    ext = os.path.splitext(orig_name)[1].lower()

    if ext not in ALLOWED_GROUP_FILE_EXTENSIONS:
        print(f"[Group File Blocked] 非允許的副檔名格式: {ext} ({orig_name})")
        return False

    saved_name = f"group_file_{msg_id}{ext}"
    os.makedirs(upload_dir, exist_ok=True)
    local_fp = os.path.join(upload_dir, saved_name)

    try:
        with ApiClient(line_config) as api_client:
            blob_api = MessagingApiBlob(api_client)
            file_bytes = blob_api.get_message_content(msg_id)
        with open(local_fp, "wb") as f:
            f.write(file_bytes)
        file_size = len(file_bytes)
    except Exception as e:
        print(f"[Group File Download Error] {e}")
        return False

    group = _ensure_group(db, group_id, src_type, line_config)
    sender_name = _fetch_sender_name(group_id, src_type, user_id, line_config)
    now = datetime.now()

    db.add(GroupMessageLog(
        group_id=group_id,
        line_message_id=msg_id,
        sender_line_id=user_id,
        sender_name=sender_name,
        message_type="FILE",
        content=orig_name,
        saved_filename=saved_name,
        file_size=file_size,
        created_at=now,
    ))

    group.message_count = (group.message_count or 0) + 1
    group.last_message_at = now
    group.last_message_preview = f"{sender_name}: [檔案] {orig_name}"
    _update_reply_tracking(group, user_id, now, lawyer_user_ids)
    db.commit()
    return True
