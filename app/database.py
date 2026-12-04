import os
from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker, declarative_base

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./group_messages.db")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, echo=False)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def ensure_schema():
    """為既有 SQLite 資料表補齊新增欄位，避免舊資料庫啟動失敗"""
    if not DATABASE_URL.startswith("sqlite"):
        return
    new_columns = {
        "pending_reply_since": "DATETIME",
        "last_lawyer_reply_at": "DATETIME",
        "alert_sent_at": "DATETIME",
    }
    with engine.begin() as conn:
        rows = conn.execute(text("PRAGMA table_info(monitored_groups)")).fetchall()
        if not rows:
            return
        existing = {row[1] for row in rows}
        for col_name, col_type in new_columns.items():
            if col_name not in existing:
                conn.execute(text(f"ALTER TABLE monitored_groups ADD COLUMN {col_name} {col_type}"))
