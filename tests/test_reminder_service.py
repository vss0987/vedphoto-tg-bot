from datetime import datetime, timedelta

import pytest
import pytest_asyncio
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from database import Database
from services.reminder_service import (
    REMINDER_HOURS_BEFORE,
    schedule_reminder,
    cancel_reminder,
    restore_reminders,
    send_reminder,
)

from services.reminder_service import (
    ADMIN_ALERT_HOURS_BEFORE,
    schedule_admin_alert,
    cancel_admin_alert,
    send_admin_alert,
)

@pytest_asyncio.fixture
async def db(tmp_path):
    database = Database(db_path=str(tmp_path / "test.db"))
    await database.connect()
    await database.add_user(1, username="user1", first_name="Ivan")
    await database.add_user(2, username="user2", first_name="Petr")
    yield database
    await database.close()


@pytest_asyncio.fixture
async def scheduler():
    """Планировщик для тестов — запускаем, но задачи не выполняем."""
    sched = AsyncIOScheduler(timezone="Europe/Moscow")
    sched.start(paused=True)
    yield sched
    sched.shutdown(wait=False)


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, user_id, text, **kwargs):
        self.sent.append({
            "user_id": user_id,
            "text": text,
            "reply_markup": kwargs.get("reply_markup"),
        })


# ---------- schedule_reminder ----------

@pytest.mark.asyncio
async def test_schedule_reminder_creates_job(scheduler):
    order = {
        "order_id": 1,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)

    job = scheduler.get_job("reminder_1")
    assert job is not None
    booking_dt = datetime.strptime(
        f"{order['booking_date']} {order['booking_time']}", "%Y-%m-%d %H:%M"
    )
    expected = booking_dt - timedelta(hours=REMINDER_HOURS_BEFORE)
    assert abs((job.next_run_time.replace(tzinfo=None) - expected).total_seconds()) < 2


@pytest.mark.asyncio
async def test_schedule_reminder_skips_cancelled(scheduler):
    order = {
        "order_id": 2,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "cancelled",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)
    assert scheduler.get_job("reminder_2") is None


@pytest.mark.asyncio
async def test_schedule_reminder_skips_completed(scheduler):
    order = {
        "order_id": 3,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "completed",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)
    assert scheduler.get_job("reminder_3") is None


@pytest.mark.asyncio
async def test_schedule_reminder_skips_if_too_close(scheduler):
    order = {
        "order_id": 4,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)
    assert scheduler.get_job("reminder_4") is None


@pytest.mark.asyncio
async def test_schedule_reminder_replace_existing(scheduler):
    order = {
        "order_id": 5,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)
    first_run = scheduler.get_job("reminder_5").next_run_time

    order["booking_date"] = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")
    schedule_reminder(scheduler, FakeBot(), order)
    second_run = scheduler.get_job("reminder_5").next_run_time

    assert second_run > first_run
    assert len([j for j in scheduler.get_jobs() if j.id == "reminder_5"]) == 1


# ---------- cancel_reminder ----------

@pytest.mark.asyncio
async def test_cancel_reminder_removes_job(scheduler):
    order = {
        "order_id": 6,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_reminder(scheduler, FakeBot(), order)
    assert scheduler.get_job("reminder_6") is not None

    cancel_reminder(scheduler, 6)
    assert scheduler.get_job("reminder_6") is None


@pytest.mark.asyncio
async def test_cancel_reminder_no_job_does_not_raise(scheduler):
    cancel_reminder(scheduler, 999)


# ---------- restore_reminders ----------

@pytest.mark.asyncio
async def test_restore_reminders_schedules_active_orders(db, scheduler):
    await db.create_booking(1, "studio", "2027-01-15", "10:00")
    order2 = await db.create_booking(1, "street", "2027-01-16", "12:00")
    await db.update_order_status(order2["order_id"], "confirmed")
    order3 = await db.create_booking(2, "interior", "2027-01-17", "14:00")
    await db.cancel_order_for_user(order3["order_id"], 2)

    await restore_reminders(scheduler, FakeBot(), db)

    ids = {j.id for j in scheduler.get_jobs()}
    assert "reminder_1" in ids
    assert f"reminder_{order2['order_id']}" in ids
    assert f"reminder_{order3['order_id']}" not in ids


# ---------- send_reminder ----------

@pytest.mark.asyncio
async def test_send_reminder_sends_message():
    bot = FakeBot()
    await send_reminder(bot, 1, {
        "order_id": 42,
        "type": "Студия",
        "date": "2026-12-01",
        "time": "10:00",
    })
    assert len(bot.sent) == 1

    msg = bot.sent[0]
    assert msg["user_id"] == 1
    assert "Студия" in msg["text"]
    assert "2026-12-01" in msg["text"]
    assert "10:00" in msg["text"]
    assert msg["reply_markup"] is not None

    buttons = [
        btn for row in msg["reply_markup"].inline_keyboard for btn in row
    ]
    assert any(b.callback_data == "cancel_42" for b in buttons)


@pytest.mark.asyncio
async def test_send_reminder_handles_exception():
    class BrokenBot:
        async def send_message(self, *args, **kwargs):
            raise RuntimeError("telegram is down")

    await send_reminder(BrokenBot(), 1, {
        "order_id": 1, "type": "Студия", "date": "2026-12-01", "time": "10:00",
    })


@pytest.mark.asyncio
async def test_schedule_admin_alert_creates_job(scheduler):
    order = {
        "order_id": 10,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_admin_alert(scheduler, FakeBot(), order)
    assert scheduler.get_job("admin_alert_10") is not None


@pytest.mark.asyncio
async def test_schedule_admin_alert_skips_confirmed(scheduler):
    order = {
        "order_id": 11,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "confirmed",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_admin_alert(scheduler, FakeBot(), order)
    assert scheduler.get_job("admin_alert_11") is None


@pytest.mark.asyncio
async def test_cancel_admin_alert_removes_job(scheduler):
    order = {
        "order_id": 12,
        "user_id": 1,
        "photosession_type": "studio",
        "status": "pending",
        "booking_date": (datetime.now() + timedelta(days=3)).strftime("%Y-%m-%d"),
        "booking_time": "10:00",
    }
    schedule_admin_alert(scheduler, FakeBot(), order)
    assert scheduler.get_job("admin_alert_12") is not None
    cancel_admin_alert(scheduler, 12)
    assert scheduler.get_job("admin_alert_12") is None


@pytest.mark.asyncio
async def test_send_admin_alert_skips_non_pending(db):
    order = await db.create_booking(1, "studio", "2027-01-15", "10:00")
    await db.update_order_status(order["order_id"], "confirmed")

    bot = FakeBot()
    await send_admin_alert(bot, order["order_id"])
    assert len(bot.sent) == 0  # ничего не отправили