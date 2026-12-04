import uuid
from datetime import datetime
from sqlalchemy import Column, String, Text, DateTime, Integer, Boolean, ForeignKey
from app.database import Base


def _gen_id() -> str:
    return str(uuid.uuid4())


class MonitoredGroup(Base):
    """已監聽之 LINE 群組 / 多人聊天室主檔"""
    __tablename__ = "monitored_groups"

    id = Column(String(36), primary_key=True, default=_gen_id)
    group_id = Column(String(64), unique=True, index=True, nullable=False)
    group_type = Column(String(16), default="group")  # group / room
    group_name = Column(String(200), nullable=True)
    status = Column(String(20), default="ACTIVE")  # ACTIVE / LEFT
    message_count = Column(Integer, default=0)
    last_message_at = Column(DateTime, nullable=True)
    last_message_preview = Column(String(255), nullable=True)
    pending_reply_since = Column(DateTime, nullable=True, index=True)
    last_lawyer_reply_at = Column(DateTime, nullable=True)
    alert_sent_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.now)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)


class GroupMessageLog(Base):
    """群組訊息存證紀錄（文字、圖片、檔案）"""
    __tablename__ = "group_message_logs"

    id = Column(String(36), primary_key=True, default=_gen_id)
    group_id = Column(String(64), ForeignKey("monitored_groups.group_id"), index=True, nullable=False)
    line_message_id = Column(String(64), unique=True, index=True, nullable=True)
    sender_line_id = Column(String(64), index=True, nullable=True)
    sender_name = Column(String(120), nullable=True)
    message_type = Column(String(20), nullable=False)  # TEXT / IMAGE / FILE / SYSTEM
    content = Column(Text, nullable=True)              # 文字內容或原始檔名
    saved_filename = Column(String(255), nullable=True) # 本地儲存檔名（位於 UPLOAD_DIR）
    file_size = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.now, index=True)


class AlertSettings(Base):
    """網頁後台可編輯之逾時未回覆與 SMTP 寄信設定（單筆 id=1）"""
    __tablename__ = "alert_settings"

    id = Column(Integer, primary_key=True, default=1)
    lawyer_user_ids = Column(Text, default="")
    timeout_minutes = Column(Integer, default=30)
    check_interval_seconds = Column(Integer, default=60)
    lawyer_email = Column(Text, default="")
    smtp_host = Column(String(255), default="smtp.gmail.com")
    smtp_port = Column(Integer, default=587)
    smtp_user = Column(String(255), default="")
    smtp_password = Column(String(255), default="")
    smtp_from = Column(String(255), default="")
    smtp_use_ssl = Column(Boolean, default=False)
    updated_at = Column(DateTime, default=datetime.now, onupdate=datetime.now)
