"""Планирование и отправка напоминаний о съёмке."""

import logging
from datetime import datetime, timedelta

from database import db
from handlers.admin_notify import user_link, notify_admin

from aiogram import Bot
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from constants import TYPE_NAMES

from aiogram.utils.keyboard import InlineKeyboardBuilder

logger = logging.getLogger(__name__)

REMINDER_HOURS_BEFORE = 24  # за сколько часов напоминать
ADMIN_ALERT_HOURS_BEFORE = 3


async def send_reminder(bot: Bot, user_id: int, order_info: dict) -> None:
    """Отправляет пользователю напоминание о съёмке."""
    try:
        builder = InlineKeyboardBuilder()
        builder.button(
            text="❌ Отменить запись",
            callback_data=f"cancel_{order_info['order_id']}",
        )
        builder.button(
            text="✅ Оставить",
            callback_data=f"reminder_keep_{order_info['order_id']}",
        )
        builder.adjust(2)

        await bot.send_message(
            user_id,
            "🔔 <b>Напоминание о съёмке</b>\n\n"
            f"📸 {order_info['type']}\n"
            f"📅 {order_info['date']} в {order_info['time']}\n\n"
            "Если планы изменились, вы можете отменить запись одной кнопкой ниже.",
            reply_markup=builder.as_markup(),
        )
        logger.info(
            "Reminder sent to user %s for order %s",
            user_id, order_info["order_id"],
        )
    except Exception:
        logger.exception("Failed to send reminder to user %s", user_id)


def schedule_reminder(
    scheduler: AsyncIOScheduler,
    bot: Bot,
    order: dict,
) -> None:
    """Ставит задачу напоминания для одного заказа (если время ещё не прошло)."""
    if bot is None:
        logger.warning("schedule_reminder called with bot=None, skipping")
        return
    if order.get("status") not in ("pending", "confirmed"):
        return
    try:
        booking_dt = datetime.strptime(
            f"{order['booking_date']} {order['booking_time']}",
            "%Y-%m-%d %H:%M",
        )
    except (ValueError, TypeError, KeyError):
        return

    remind_at = booking_dt - timedelta(hours=REMINDER_HOURS_BEFORE)
    if remind_at <= datetime.now():
        return

    scheduler.add_job(
        send_reminder,
        trigger="date",
        run_date=remind_at,
        args=[bot, order["user_id"], {
            "order_id": order["order_id"],
            "type": TYPE_NAMES.get(order["photosession_type"], order["photosession_type"]),
            "date": order["booking_date"],
            "time": order["booking_time"],
        }],
        id=f"reminder_{order['order_id']}",
        replace_existing=True,
    )
    logger.info(
        "Scheduled reminder for order %s at %s",
        order["order_id"], remind_at,
    )
    schedule_admin_alert(scheduler, bot, order)


def cancel_reminder(scheduler, order_id: int) -> None:
    job_id = f"reminder_{order_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)
        logger.info("Reminder for order %s cancelled", order_id)
    cancel_admin_alert(scheduler, order_id)  # ← добавить

async def restore_reminders(scheduler, bot, db):
    orders = await db.get_all_orders(limit=1000)
    count = 0
    alerts = 0
    for order in orders:
        if order.get("status") in ("pending", "confirmed"):
            before = len(scheduler.get_jobs())
            schedule_reminder(scheduler, bot, order)
            if len(scheduler.get_jobs()) > before:
                count += 1
    logger.info("Restored %s reminders from database", count)

async def send_admin_alert(bot, order_id: int) -> None:
    """Уведомляет админа, что клиент не подтвердил заказ за N часов."""
    from database import db
    from handlers.admin_notify import user_link, notify_admin
    from constants import TYPE_NAMES

    order = await db.get_order(order_id)
    if not order or order["status"] != "pending":
        return

    user = await db.get_user(order["user_id"])
    username = user["username"] if user else None
    phone = user["phone"] if user else None
    link = user_link(order["user_id"], username, order.get("full_name"))

    phone_line = f"📞 {phone}\n" if phone else ""
    await notify_admin(
        bot,
        "⚠️ <b>Клиент не подтвердил запись</b>\n\n"
        f"👤 {link}\n"
        f"{phone_line}"
        f"📸 {TYPE_NAMES.get(order['photosession_type'], order['photosession_type'])}\n"
        f"📅 {order['booking_date']} в {order['booking_time']}\n"
        f"#{order['order_id']}\n\n"
        f"До съёмки меньше {ADMIN_ALERT_HOURS_BEFORE} ч. Стоит позвонить и уточнить.",
    )
    logger.info("Admin alert sent for order %s", order_id)

def schedule_admin_alert(scheduler, bot, order: dict) -> None:
    """Ставит задачу уведомления админа за N часов до съёмки."""
    if bot is None or order.get("status") != "pending":
        return
    try:
        booking_dt = datetime.strptime(
            f"{order['booking_date']} {order['booking_time']}",
            "%Y-%m-%d %H:%M",
        )
    except (ValueError, TypeError, KeyError):
        return

    alert_at = booking_dt - timedelta(hours=ADMIN_ALERT_HOURS_BEFORE)
    if alert_at <= datetime.now():
        return

    scheduler.add_job(
        send_admin_alert,
        trigger="date",
        run_date=alert_at,
        args=[bot, order["order_id"]],
        id=f"admin_alert_{order['order_id']}",
        replace_existing=True,
    )
    logger.info("Scheduled admin alert for order %s at %s", order["order_id"], alert_at)


def cancel_admin_alert(scheduler, order_id: int) -> None:
    job_id = f"admin_alert_{order_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)