import asyncio
import csv
import io
import os
import time
from collections import OrderedDict
from contextlib import asynccontextmanager
from urllib.parse import quote

from dotenv import load_dotenv
from fastapi import FastAPI, Request, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response, HTMLResponse, FileResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import Configuration
from linebot.v3.webhooks import (
    MessageEvent, TextMessageContent, ImageMessageContent,
    FileMessageContent, JoinEvent, LeaveEvent
)

from app.database import engine, Base, SessionLocal, get_db, ensure_schema
from app.models import MonitoredGroup, GroupMessageLog
from app import group_listener, notifier

load_dotenv()

Base.metadata.create_all(bind=engine)
ensure_schema()

LINE_TOKEN = os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip()
LINE_SECRET = os.getenv("LINE_CHANNEL_SECRET", "").strip()
UPLOAD_DIR = os.getenv("UPLOAD_DIR", "uploads").strip() or "uploads"
VIEWER_TOKEN = os.getenv("VIEWER_TOKEN", "").strip()

os.makedirs(UPLOAD_DIR, exist_ok=True)

line_config = Configuration(access_token=LINE_TOKEN)
line_handler = WebhookHandler(LINE_SECRET or "dev_secret_placeholder")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
templates = Jinja2Templates(directory=os.path.join(BASE_DIR, "templates"))

async def _unreplied_monitor_loop():
    """背景定時檢查是否有群組超過時間未回覆並寄送通知信"""
    while True:
        try:
            await asyncio.to_thread(notifier.check_unreplied_groups_once)
        except Exception as e:
            print(f"[Unreplied Monitor Loop Error] {e}")
        interval = notifier.get_check_interval_seconds()
        await asyncio.sleep(interval)


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    task = asyncio.create_task(_unreplied_monitor_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="LINE 群組訊息監聽系統 (獨立版)", lifespan=lifespan)


class EventDeduplicator:
    """記憶體中近期 Webhook 事件去重器，防止 LINE 逾時重送導致重複記錄"""
    def __init__(self, max_size: int = 2000, ttl_seconds: int = 600):
        self.max_size = max_size
        self.ttl = ttl_seconds
        self.cache: OrderedDict[str, float] = OrderedDict()

    def is_duplicate(self, event_id: str) -> bool:
        if not event_id:
            return False
        now = time.time()
        expired = [k for k, ts in self.cache.items() if now - ts > self.ttl]
        for k in expired:
            self.cache.pop(k, None)
        if event_id in self.cache:
            return True
        self.cache[event_id] = now
        if len(self.cache) > self.max_size:
            self.cache.popitem(last=False)
        return False


event_dedup = EventDeduplicator()


def _check_viewer_auth(request: Request, token: str = ""):
    """選填的簡易瀏覽驗證（若 .env 有設定 VIEWER_TOKEN 才檢查）"""
    if not VIEWER_TOKEN:
        return
    hdr_token = request.headers.get("X-Viewer-Token", "")
    q_token = token or request.query_params.get("token", "")
    if hdr_token != VIEWER_TOKEN and q_token != VIEWER_TOKEN:
        raise HTTPException(status_code=401, detail="請提供正確的 VIEWER_TOKEN")


def _safe_handle_webhook(body_str: str, signature: str):
    """背景執行 Webhook 處理，不阻塞 LINE 平台 200 OK 回應"""
    try:
        if LINE_SECRET:
            line_handler.handle(body_str, signature)
        else:
            line_handler.handle(body_str, "dev_no_secret")
    except Exception as e:
        print(f"[Webhook Background Error] {e}")


# ===========================================================================
# LINE Webhook 接收端點（支援 /webhook/line 與 /）
# ===========================================================================
@app.post("/")
@app.post("/webhook/line")
async def line_webhook(request: Request, background_tasks: BackgroundTasks):
    body_bytes = await request.body()
    body_str = body_bytes.decode("utf-8")
    signature = request.headers.get("X-Line-Signature", "")

    if LINE_SECRET:
        if not signature:
            return Response(content="Missing X-Line-Signature", status_code=400)
        try:
            payload = line_handler.parser.parse(body_str, signature, as_payload=True)
        except InvalidSignatureError:
            return Response(content="Invalid Signature", status_code=400)
        except Exception as e:
            print(f"[Webhook Parse Error] {e}")
            return Response(content="Invalid Request", status_code=400)
    else:
        print("[Warning] LINE_CHANNEL_SECRET 未設定，開發模式下略過簽章驗證")
        try:
            line_handler.parser.signature_validator.validate = lambda body, sig: True
            payload = line_handler.parser.parse(body_str, "dev_no_secret", as_payload=True)
        except Exception as e:
            print(f"[Webhook Parse Error] {e}")
            return Response(content="Invalid Request", status_code=400)

    has_events = False
    is_all_dup = True
    for ev in payload.events:
        has_events = True
        ev_id = getattr(ev, "webhook_event_id", None)
        if not ev_id or not event_dedup.is_duplicate(ev_id):
            is_all_dup = False

    if has_events and is_all_dup:
        return "OK"

    background_tasks.add_task(_safe_handle_webhook, body_str, signature)
    return "OK"


# ===========================================================================
# LINE 事件監聽器（僅處理群組 group / 多人聊天室 room）
# ===========================================================================
@line_handler.add(JoinEvent)
def on_join(event):
    if getattr(event.source, "type", "") in ("group", "room"):
        with SessionLocal() as db:
            group_listener.handle_group_join(event, db, line_config)


@line_handler.add(LeaveEvent)
def on_leave(event):
    if getattr(event.source, "type", "") in ("group", "room"):
        with SessionLocal() as db:
            group_listener.handle_group_leave(event, db)


@line_handler.add(MessageEvent, message=TextMessageContent)
def on_text_message(event):
    if getattr(event.source, "type", "") in ("group", "room"):
        with SessionLocal() as db:
            group_listener.handle_group_text(event, db, line_config)


@line_handler.add(MessageEvent, message=ImageMessageContent)
def on_image_message(event):
    if getattr(event.source, "type", "") in ("group", "room"):
        with SessionLocal() as db:
            group_listener.handle_group_image(event, db, line_config, upload_dir=UPLOAD_DIR)


@line_handler.add(MessageEvent, message=FileMessageContent)
def on_file_message(event):
    if getattr(event.source, "type", "") in ("group", "room"):
        with SessionLocal() as db:
            group_listener.handle_group_file(event, db, line_config, upload_dir=UPLOAD_DIR)


# ===========================================================================
# 網頁檢視後台 & JSON/CSV API（供查看或外部系統串接）
# ===========================================================================
@app.get("/", response_class=HTMLResponse)
def dashboard_page(
    request: Request,
    group_id: str = Query("", description="指定群組 ID"),
    q: str = Query("", description="搜尋關鍵字"),
    token: str = Query("", description="選填驗證 Token"),
    db=Depends(get_db)
):
    _check_viewer_auth(request, token)
    groups = db.query(MonitoredGroup).order_by(MonitoredGroup.last_message_at.desc().nullslast()).all()
    selected_group = None
    messages = []

    active_gid = group_id or (groups[0].group_id if groups else "")
    if active_gid:
        selected_group = db.query(MonitoredGroup).filter(MonitoredGroup.group_id == active_gid).first()
        msg_query = db.query(GroupMessageLog).filter(GroupMessageLog.group_id == active_gid)
        if q.strip():
            kw = f"%{q.strip()}%"
            msg_query = msg_query.filter(
                (GroupMessageLog.content.ilike(kw)) | (GroupMessageLog.sender_name.ilike(kw))
            )
        messages = msg_query.order_by(GroupMessageLog.created_at.asc()).all()

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "groups": groups,
            "selected_group": selected_group,
            "messages": messages,
            "active_gid": active_gid,
            "keyword": q,
            "token": token,
            "lawyer_user_ids": notifier.get_lawyer_user_ids(db),
        },
    )


@app.get("/files/{filename}")
def get_uploaded_file(filename: str, request: Request, token: str = Query("")):
    """安全讀取已下載之群組圖片或檔案"""
    _check_viewer_auth(request, token)
    safe_name = os.path.basename(filename)
    fp = os.path.join(UPLOAD_DIR, safe_name)
    if not os.path.isfile(fp):
        raise HTTPException(status_code=404, detail="找不到檔案")
    return FileResponse(fp, filename=safe_name)


@app.get("/api/groups")
def api_list_groups(request: Request, token: str = Query(""), db=Depends(get_db)):
    """取得所有已監聽群組清單 (JSON)"""
    _check_viewer_auth(request, token)
    groups = db.query(MonitoredGroup).order_by(MonitoredGroup.last_message_at.desc().nullslast()).all()
    return [
        {
            "group_id": g.group_id,
            "group_type": g.group_type,
            "group_name": g.group_name,
            "status": g.status,
            "message_count": g.message_count,
            "last_message_at": g.last_message_at.isoformat() if g.last_message_at else None,
            "last_message_preview": g.last_message_preview,
            "pending_reply_since": g.pending_reply_since.isoformat() if g.pending_reply_since else None,
            "last_lawyer_reply_at": g.last_lawyer_reply_at.isoformat() if g.last_lawyer_reply_at else None,
            "alert_sent_at": g.alert_sent_at.isoformat() if g.alert_sent_at else None,
        }
        for g in groups
    ]


@app.get("/api/groups/{group_id}/messages")
def api_list_messages(
    group_id: str,
    request: Request,
    limit: int = Query(200, ge=1, le=1000),
    token: str = Query(""),
    db=Depends(get_db)
):
    """取得指定群組之對話紀錄 (JSON)"""
    _check_viewer_auth(request, token)
    msgs = (
        db.query(GroupMessageLog)
        .filter(GroupMessageLog.group_id == group_id)
        .order_by(GroupMessageLog.created_at.desc())
        .limit(limit)
        .all()
    )
    msgs.reverse()
    return [
        {
            "id": m.id,
            "line_message_id": m.line_message_id,
            "sender_line_id": m.sender_line_id,
            "sender_name": m.sender_name,
            "message_type": m.message_type,
            "content": m.content,
            "file_url": f"/files/{m.saved_filename}" if m.saved_filename else None,
            "file_size": m.file_size,
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in msgs
    ]


@app.get("/api/groups/{group_id}/export.csv")
def export_group_csv(group_id: str, request: Request, token: str = Query(""), db=Depends(get_db)):
    """匯出指定群組所有對話紀錄為 CSV（含 BOM 支援 Excel 直接開啟）"""
    _check_viewer_auth(request, token)
    group = db.query(MonitoredGroup).filter(MonitoredGroup.group_id == group_id).first()
    if not group:
        raise HTTPException(status_code=404, detail="找不到群組")

    msgs = (
        db.query(GroupMessageLog)
        .filter(GroupMessageLog.group_id == group_id)
        .order_by(GroupMessageLog.created_at.asc())
        .all()
    )

    buf = io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for Excel
    writer = csv.writer(buf)
    writer.writerow(["時間", "發話者", "User ID", "訊息類型", "內容/檔名", "本地檔案"])
    for m in msgs:
        writer.writerow([
            m.created_at.strftime("%Y-%m-%d %H:%M:%S") if m.created_at else "",
            m.sender_name or "",
            m.sender_line_id or "",
            m.message_type,
            m.content or "",
            m.saved_filename or "",
        ])

    filename = f"line_group_{group_id[:10]}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@app.get("/api/settings")
def api_get_settings(request: Request, token: str = Query(""), db=Depends(get_db)):
    """取得目前逾時提醒與 SMTP 設定（密碼不回傳明文）"""
    _check_viewer_auth(request, token)
    s = notifier.get_effective_settings(db)
    return {
        "lawyer_user_ids": s["lawyer_user_ids"],
        "timeout_minutes": s["timeout_minutes"],
        "check_interval_seconds": s["check_interval_seconds"],
        "lawyer_email": s["lawyer_email"],
        "smtp_host": s["smtp_host"],
        "smtp_port": s["smtp_port"],
        "smtp_user": s["smtp_user"],
        "has_smtp_password": bool(s["smtp_password"]),
        "smtp_from": s["smtp_from"],
        "smtp_use_ssl": s["smtp_use_ssl"],
        "email_configured": notifier.is_email_configured(db),
    }


@app.post("/api/settings")
async def api_update_settings(request: Request, token: str = Query(""), db=Depends(get_db)):
    """儲存網頁後台設定並立即生效"""
    _check_viewer_auth(request, token)
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="請求格式錯誤")
    try:
        notifier.save_alert_settings(db, payload)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=400, detail=f"欄位格式錯誤: {e}")
    return {"ok": True, "email_configured": notifier.is_email_configured(db)}


@app.post("/api/settings/test-email")
async def api_test_email(request: Request, token: str = Query(""), db=Depends(get_db)):
    """寄送測試信驗證目前設定"""
    _check_viewer_auth(request, token)
    try:
        await asyncio.to_thread(notifier.send_test_email, db)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"寄信失敗：{e}")
    return {"ok": True, "message": "測試信已寄出，請檢查律師信箱"}


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "line_configured": bool(LINE_TOKEN and LINE_SECRET),
        "email_configured": notifier.is_email_configured(),
        "lawyer_user_ids_count": len(notifier.get_lawyer_user_ids()),
        "no_reply_timeout_minutes": notifier.get_timeout_minutes(),
    }
