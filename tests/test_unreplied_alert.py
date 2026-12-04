import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import MonitoredGroup, GroupMessageLog
from app import group_listener, notifier


def _make_text_event(group_id: str, user_id: str, text: str, msg_id: str):
    return SimpleNamespace(
        source=SimpleNamespace(type="group", group_id=group_id, user_id=user_id),
        message=SimpleNamespace(id=msg_id, text=text),
    )


def _make_leave_event(group_id: str):
    return SimpleNamespace(
        source=SimpleNamespace(type="group", group_id=group_id, user_id=""),
    )


class TestUnrepliedAlert(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=self.engine)
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        self.lawyer_ids = {"U_LAWYER_1"}
        self.line_config = SimpleNamespace(access_token="")

    def test_client_unreplied_triggers_once_and_resets_on_lawyer_reply(self):
        gid = "C_GROUP_1"
        with self.Session() as db:
            group_listener.handle_group_text(
                _make_text_event(gid, "U_CLIENT_1", "請問案件進度？", "m1"),
                db,
                self.line_config,
                lawyer_user_ids=self.lawyer_ids,
            )
            grp = db.query(MonitoredGroup).filter_by(group_id=gid).first()
            first_pending = grp.pending_reply_since
            self.assertIsNotNone(first_pending)
            self.assertIsNone(grp.alert_sent_at)

            # 客戶再傳第二則訊息，起算時間應維持第一則的時間
            group_listener.handle_group_text(
                _make_text_event(gid, "U_CLIENT_1", "有人在嗎？", "m2"),
                db,
                self.line_config,
                lawyer_user_ids=self.lawyer_ids,
            )
            db.refresh(grp)
            self.assertEqual(grp.pending_reply_since, first_pending)

        sent_calls = []

        def fake_send(group, msgs, elapsed):
            sent_calls.append((group.group_id, [m.content for m in msgs], elapsed))

        # 尚未逾時（10 分鐘後，門檻 30 分鐘）
        count_early = notifier.check_unreplied_groups_once(
            db_session_factory=self.Session,
            send_fn=fake_send,
            now=first_pending + timedelta(minutes=10),
            timeout_minutes=30,
        )
        self.assertEqual(count_early, 0)
        self.assertEqual(len(sent_calls), 0)

        # 已逾時（35 分鐘後）-> 應寄出 1 封信
        count_due = notifier.check_unreplied_groups_once(
            db_session_factory=self.Session,
            send_fn=fake_send,
            now=first_pending + timedelta(minutes=35),
            timeout_minutes=30,
        )
        self.assertEqual(count_due, 1)
        self.assertEqual(len(sent_calls), 1)
        self.assertEqual(sent_calls[0][0], gid)
        self.assertEqual(sent_calls[0][1], ["請問案件進度？", "有人在嗎？"])
        self.assertGreaterEqual(sent_calls[0][2], 35)

        # 再次檢查不應重複寄信
        count_repeat = notifier.check_unreplied_groups_once(
            db_session_factory=self.Session,
            send_fn=fake_send,
            now=first_pending + timedelta(minutes=40),
            timeout_minutes=30,
        )
        self.assertEqual(count_repeat, 0)
        self.assertEqual(len(sent_calls), 1)

        # 律師回覆後，應清除等待狀態與已寄信標記
        with self.Session() as db:
            group_listener.handle_group_text(
                _make_text_event(gid, "U_LAWYER_1", "您好，已為您確認進度。", "m3"),
                db,
                self.line_config,
                lawyer_user_ids=self.lawyer_ids,
            )
            grp = db.query(MonitoredGroup).filter_by(group_id=gid).first()
            self.assertIsNone(grp.pending_reply_since)
            self.assertIsNone(grp.alert_sent_at)
            self.assertIsNotNone(grp.last_lawyer_reply_at)

    def test_leave_group_clears_pending(self):
        gid = "C_GROUP_2"
        with self.Session() as db:
            group_listener.handle_group_text(
                _make_text_event(gid, "U_CLIENT_2", "測試訊息", "m10"),
                db,
                self.line_config,
                lawyer_user_ids=self.lawyer_ids,
            )
            grp = db.query(MonitoredGroup).filter_by(group_id=gid).first()
            pending_at = grp.pending_reply_since
            self.assertIsNotNone(pending_at)

            group_listener.handle_group_leave(_make_leave_event(gid), db)
            db.refresh(grp)
            self.assertEqual(grp.status, "LEFT")
            self.assertIsNone(grp.pending_reply_since)

        sent_calls = []
        count = notifier.check_unreplied_groups_once(
            db_session_factory=self.Session,
            send_fn=lambda g, m, e: sent_calls.append(g.group_id),
            now=pending_at + timedelta(minutes=60),
            timeout_minutes=30,
        )
        self.assertEqual(count, 0)
        self.assertEqual(sent_calls, [])

    def test_save_and_read_alert_settings_in_db(self):
        with self.Session() as db:
            notifier.save_alert_settings(db, {
                "lawyer_user_ids": "U_A, U_B",
                "timeout_minutes": 15,
                "check_interval_seconds": 30,
                "lawyer_email": "boss@law.tw",
                "smtp_host": "smtp.gmail.com",
                "smtp_port": 587,
                "smtp_user": "sender@gmail.com",
                "smtp_password": "secret_app_pw",
                "smtp_use_ssl": False,
            })
            # 留空密碼再次儲存不應覆蓋原密碼
            notifier.save_alert_settings(db, {
                "timeout_minutes": 20,
                "smtp_password": "",
            })
            eff = notifier.get_effective_settings(db)
            self.assertEqual(eff["lawyer_user_ids"], "U_A, U_B")
            self.assertEqual(eff["timeout_minutes"], 20)
            self.assertEqual(eff["lawyer_email"], "boss@law.tw")
            self.assertEqual(eff["smtp_password"], "secret_app_pw")
            self.assertEqual(notifier.get_lawyer_user_ids(db), {"U_A", "U_B"})


if __name__ == "__main__":
    unittest.main()
