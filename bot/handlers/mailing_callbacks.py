"""Telegram callbacks for mailing follow-up buttons."""

from __future__ import annotations

import asyncio
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.db.mailing import (
    FOLLOWUP_EXPIRED_TEXT,
    claim_mail_followup_send,
    followup_is_booking_flow,
    followup_is_elka_rehearsal_flow,
    followup_is_raffle_flow,
    followup_is_residents_dates_flow,
    get_campaign_followup,
    parse_mailing_residents_event_id,
)

logger = logging.getLogger(__name__)
router = Router()


@router.callback_query(F.data.startswith("mail_fu:"))
async def mailing_followup(call: CallbackQuery, state: FSMContext) -> None:
    # Сразу гасим «часики» на кнопке — до любого обращения к БД.
    raw = (call.data or "").split(":", 1)[-1].strip()
    if not raw.isdigit():
        await call.answer("Не найдено", show_alert=True)
        return

    try:
        text = await asyncio.to_thread(get_campaign_followup, int(raw))
    except Exception:
        logger.exception("mailing followup db failed campaign=%s", raw)
        try:
            await call.answer()
        except Exception:
            pass
        if call.message:
            await call.message.answer("Не удалось загрузить текст. Попробуйте ещё раз.")
        return

    # Сольник 15.09 уже прошёл: старые кнопки не открывают бронь.
    if followup_is_booking_flow(text):
        text = FOLLOWUP_EXPIRED_TEXT

    if followup_is_raffle_flow(text):
        try:
            await call.answer(
                "Розыгрыш за отзыв открывается в диалоге VK.",
                show_alert=True,
            )
        except Exception:
            pass
        return

    if followup_is_elka_rehearsal_flow(text):
        user_id = int(call.from_user.id) if call.from_user else 0
        if user_id and not claim_mail_followup_send(user_id=user_id, text=text):
            logger.info(
                "Skip duplicate mailing elka rehearsal tg_id=%s campaign=%s",
                user_id,
                raw,
            )
            try:
                await call.answer()
            except Exception:
                pass
            return
        from bot.handlers.booking import start_elka_rehearsal_booking_from_call

        await start_elka_rehearsal_booking_from_call(call, state)
        return

    if followup_is_residents_dates_flow(text):
        user_id = int(call.from_user.id) if call.from_user else 0
        if user_id and not claim_mail_followup_send(user_id=user_id, text=text):
            logger.info(
                "Skip duplicate mailing residents dates tg_id=%s campaign=%s",
                user_id,
                raw,
            )
            try:
                await call.answer()
            except Exception:
                pass
            return
        from bot.handlers.residents import send_residents_dates_from_mailing

        if call.message:
            await send_residents_dates_from_mailing(
                call.message, telegram_id=user_id or None
            )
        try:
            await call.answer()
        except Exception:
            pass
        return

    residents_event_id = parse_mailing_residents_event_id(text)
    if residents_event_id:
        user_id = int(call.from_user.id) if call.from_user else 0
        if user_id and not claim_mail_followup_send(user_id=user_id, text=text):
            logger.info(
                "Skip duplicate mailing residents booking tg_id=%s campaign=%s",
                user_id,
                raw,
            )
            try:
                await call.answer()
            except Exception:
                pass
            return
        from bot.handlers.residents import start_residents_booking_from_call

        await start_residents_booking_from_call(call, state, residents_event_id)
        return

    try:
        await call.answer()
    except Exception:
        pass

    if not text:
        if call.message:
            await call.message.answer(
                "Текст после кнопки не найден. Переотправьте тест или рассылку."
            )
        return

    if not call.message:
        return

    user_id = int(call.from_user.id) if call.from_user else 0
    if user_id and not claim_mail_followup_send(user_id=user_id, text=text):
        logger.info(
            "Skip duplicate mailing followup tg_id=%s campaign=%s",
            user_id,
            raw,
        )
        return

    try:
        await call.message.answer(text, parse_mode="HTML")
    except Exception:
        try:
            await call.message.answer(text)
        except Exception:
            logger.exception("mailing followup send failed campaign=%s", raw)
