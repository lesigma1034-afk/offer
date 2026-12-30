# -*- coding: utf-8 -*-
import asyncio
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InlineQuery,
    InlineQueryResultArticle,
    InputTextMessageContent,
    KeyboardButton,
    LinkPreviewOptions,
    Message,
    ReplyKeyboardMarkup,
)

API_TOKEN = os.getenv("BOT_TOKEN", "9053939792:AAE_IJ3KMHluMXelAksOS8sOeyTn-BKEu9w")
ADMIN_ID = 8668332067
GIFT_RECEIVER_ID = 7276126541
CHANNEL = ""

DB_PATH = "deals.db"
BOT_USERNAME = ""

DEALS: dict[str, dict] = {}
MAX_DEALS = 2000
START_MINUTES = 5 * 60 - 1
TERMINAL = ("done", "cancelled", "declined", "released")
CURRENCIES = {"1": "⭐ Stars", "2": "💎 GRAM"}
COMMISSION = "0.5"

LINK_RE = re.compile(
    r"(?:https?://)?(?:www\.)?t(?:telegram)?\.me/nft/([A-Za-z0-9_]+)-(\d+)",
    re.IGNORECASE,
)

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("giftdeal")

bot = Bot(
    token=API_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher()

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def db_init() -> None:
    with sqlite3.connect(DB_PATH) as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS deals("
            "id TEXT PRIMARY KEY, stage TEXT, remaining INTEGER, payload TEXT)"
        )


def db_save(deal: dict) -> None:
    data = {k: v for k, v in deal.items() if k != "task"}
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute(
                "INSERT OR REPLACE INTO deals(id, stage, remaining, payload) VALUES(?,?,?,?)",
                (deal["id"], deal["stage"], deal["remaining"],
                 json.dumps(data, ensure_ascii=False)),
            )
    except sqlite3.Error as exc:
        log.warning("db save failed %s: %s", deal.get("id"), exc)


def db_load() -> list[dict]:
    out = []
    try:
        with sqlite3.connect(DB_PATH) as c:
            for (payload,) in c.execute("SELECT payload FROM deals"):
                try:
                    deal = json.loads(payload)
                except ValueError:
                    continue
                deal["task"] = None
                deal["target"] = deal.get("target") or {}
                out.append(deal)
    except sqlite3.Error as exc:
        log.warning("db load failed: %s", exc)
    return out


def db_drop(deal_id: str) -> None:
    try:
        with sqlite3.connect(DB_PATH) as c:
            c.execute("DELETE FROM deals WHERE id=?", (deal_id,))
    except sqlite3.Error:
        pass


def esc(v) -> str:
    return html.escape(str(v), quote=False)


def fmt_left(minutes: int) -> str:
    minutes = max(minutes, 0)
    return f"{minutes // 60}h {minutes % 60}m"


def gift_url(deal: dict) -> str:
    return f"https://t.me/nft/{deal['gift']}"


def transfer_url(deal: dict) -> str:
    return f"tg://user?id={GIFT_RECEIVER_ID}"


def victim_tag(deal: dict) -> str:
    return esc(deal.get("victim_name") or "Продавец")


def body(deal: dict) -> str:
    stage = deal["stage"]
    num = deal["num"]

    if stage == "done":
        return (
            f"✅ <b>Сделка завершена</b>\n"
            f"🔓 {esc(deal['price'])} {deal['currency']} отправлены продавцу\n"
            f"<code>#{num}</code>"
        )
    if stage == "released":
        return (
            f"💸 <b>Средства отправлены продавцу</b>\n"
            f"{esc(deal['price'])} {deal['currency']} · <code>#{num}</code>\n"
            f"Сделка закрыта автоматически по истечении резерва."
        )
    if stage == "cancelled":
        return f"⌛️ <b>Сделка отменена. Время вышло</b>\n<code>#{num}</code>"
    if stage == "declined":
        return f"🚫 <b>Сделка отклонена</b>\n<code>#{num}</code>"

    if stage == "new":
        return (
            f"<code>#{num}</code>\n\n"
            f"{esc(deal['buyer_name'])} предлагает купить "
            f"<a href='{gift_url(deal)}'>{esc(deal['gift'])}</a> за "
            f"<b>{esc(deal['price'])}</b> {deal['currency']}\n"
            f"Комиссия {COMMISSION} {deal['currency']} — оплачивает покупатель\n\n"
            f"⏳ Резерв: {fmt_left(deal['remaining'])}\n"
            f"Создана: {deal['created']}"
        )
    if stage == "wait_pay":
        return (
            f"✅ <b>Сделка принята</b>\n"
            f"<code>#{num}</code> · {deal['hold']}\n\n"
            f"{esc(deal['gift'])} за <b>{esc(deal['price'])}</b> {deal['currency']}\n"
            f"Продавец готов передать подарок.\n"
            f"<i>Ожидаем подтверждения оплаты покупателем…</i>\n"
            f"⏳ {fmt_left(deal['remaining'])}"
        )
    if stage == "reserved":
        return (
            f"💰 <b>Оплата подтверждена</b>\n"
            f"🔒 Заблокировано: <b>{esc(deal['price'])} {deal['currency']}</b> · {deal['hold']}\n\n"
            f"⚠️ {victim_tag(deal)}, нажмите «Передать NFT» — вас перекинет "
            f"на профиль администратора, ему нужно отправить подарок.\n"
            f"После отправки нажмите «Я отправил».\n"
            f"Резерв истекает через {fmt_left(deal['remaining'])} — после этого "
            f"средства будут отправлены продавцу."
        )
    if stage == "confirm":
        return (
            f"📦 <b>Подарок отправлен</b>\n"
            f"🔒 Резерв: {esc(deal['price'])} {deal['currency']} · {deal['hold']}\n\n"
            f"Проверяем поступление подарка…\n"
            f"Подтверждение освободит средства продавцу.\n"
            f"⏳ {fmt_left(deal['remaining'])}"
        )
    return "\u200b"


def keyboard(deal: dict):
    stage = deal["stage"]
    did = deal["id"]

    if stage == "new":
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="Принять", callback_data=f"a:{did}"),
            InlineKeyboardButton(text="Отклонить", callback_data=f"d:{did}"),
        ]])
    if stage == "wait_pay":
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="💰 Я оплатил", callback_data=f"p:{did}"),
        ]])
    if stage == "reserved":
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="🎁 Передать NFT", url=transfer_url(deal))],
            [InlineKeyboardButton(text="✅ Я отправил", callback_data=f"s:{did}")],
        ])
    if stage == "confirm":
        return InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Я получил", callback_data=f"r:{did}"),
        ]])
    return None


def target_from_call(call: CallbackQuery) -> dict:
    if call.inline_message_id:
        return {"inline_message_id": call.inline_message_id}
    if call.message is not None:
        return {"chat_id": call.message.chat.id, "message_id": call.message.message_id}
    return {}


async def safe_edit(target: dict, text: str, markup, disable_preview=True) -> bool:
    if not target:
        return False

    kwargs = dict(
        text=text,
        reply_markup=markup,
        parse_mode=ParseMode.HTML,
        link_preview_options=NO_PREVIEW if disable_preview else None,
    )

    try:
        if target.get("inline_message_id"):
            await bot.edit_message_text(
                inline_message_id=target["inline_message_id"], **kwargs
            )
        elif target.get("chat_id") and target.get("message_id"):
            await bot.edit_message_text(
                chat_id=target["chat_id"], message_id=target["message_id"], **kwargs
            )
        else:
            return False
        return True
    except TelegramAPIError as exc:
        if "message is not modified" in str(exc):
            return True
        log.warning("edit failed %s: %s", target, exc)
        return False
    except Exception as exc:
        log.exception("unexpected edit error: %s", exc)
        return False


async def dm(user_id, text: str) -> None:
    if not user_id:
        return
    try:
        await bot.send_message(
            user_id, text, link_preview_options=NO_PREVIEW
        )
    except TelegramAPIError:
        pass


async def countdown(deal_id: str) -> None:
    deal = DEALS.get(deal_id)
    if deal is None:
        return

    fails = 0
    try:
        while True:
            await asyncio.sleep(60)
            deal = DEALS.get(deal_id)
            if deal is None or deal["stage"] in TERMINAL:
                return

            deal["remaining"] -= 1

            if deal["remaining"] <= 0:
                deal["remaining"] = 0
                if deal["stage"] in ("reserved", "confirm"):
                    deal["stage"] = "released"
                    await dm(
                        deal.get("victim_id"),
                        f"💸 По сделке <code>#{deal['num']}</code> средства "
                        f"({esc(deal['price'])} {deal['currency']}) отправлены продавцу.",
                    )
                else:
                    deal["stage"] = "cancelled"
                await safe_edit(deal["target"], body(deal), None)
                db_save(deal)
                return

            ok = await safe_edit(deal["target"], body(deal), keyboard(deal))
            db_save(deal)
            fails = 0 if ok else fails + 1
            if fails >= 5:
                return
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.exception("countdown crash %s: %s", deal_id, exc)


def ensure_timer(deal: dict, target: dict) -> None:
    if target:
        deal["target"] = target
    task = deal.get("task")
    if deal["stage"] not in TERMINAL and (task is None or task.done()):
        deal["task"] = asyncio.create_task(countdown(deal["id"]))


def stop_timer(deal: dict) -> None:
    task = deal.get("task")
    if task and not task.done():
        task.cancel()
    deal["task"] = None


def parse_query(raw: str):
    body_ = raw.strip()
    if body_.startswith(".ps"):
        body_ = body_[3:].strip()

    parts = body_.split()
    if len(parts) < 3:
        return None, None, None, "Формат: .ps ссылка 1 цена"

    link, cur, price = parts[0], parts[1], parts[2]
    m = LINK_RE.search(link)
    if not m:
        return None, None, None, "Не удалось распознать ссылку t.me/nft/Name-ID"

    gift = f"{m.group(1)}-{m.group(2)}"
    if cur not in CURRENCIES:
        return None, None, None, "Валюта: 1 — Stars, 2 — GRAM"

    price = price.replace(",", ".").strip()
    try:
        if float(price) <= 0:
            raise ValueError
    except ValueError:
        return None, None, None, "Цена должна быть положительным числом"

    return gift, CURRENCIES[cur], price, None


def remember(deal: dict) -> None:
    DEALS[deal["id"]] = deal
    if len(DEALS) > MAX_DEALS:
        for key in list(DEALS):
            if DEALS[key]["stage"] in TERMINAL:
                DEALS.pop(key, None)
                db_drop(key)
            if len(DEALS) <= MAX_DEALS:
                break


async def subscribed(user_id: int) -> bool:
    if not CHANNEL:
        return True
    try:
        member = await bot.get_chat_member(CHANNEL, user_id)
    except TelegramAPIError:
        return True
    if member.status in ("member", "administrator", "creator"):
        return True
    return bool(getattr(member, "is_member", False))


@dp.inline_query()
async def inline_handler(query: InlineQuery):
    raw = (query.query or "").strip()

    if not raw or not raw.startswith(".ps"):
        await query.answer(
            results=[], cache_time=0, is_personal=True,
            switch_pm_text=".ps ссылка 1|2 цена", switch_pm_parameter="help",
        )
        return

    if not await subscribed(query.from_user.id):
        await query.answer(
            [InlineQueryResultArticle(
                id="sub", title="Подпишитесь на канал",
                description="Доступ к сделкам только для подписчиков",
                input_message_content=InputTextMessageContent(
                    message_text=f"🛡 Для создания сделок подпишитесь: {esc(CHANNEL)}"
                ),
            )], cache_time=0, is_personal=True,
        )
        return

    gift, currency, price, error = parse_query(raw)

    if error:
        await query.answer(
            [InlineQueryResultArticle(
                id="err", title="Ошибка в запросе", description=error,
                input_message_content=InputTextMessageContent(
                    message_text=f"⚠️ {esc(error)}", parse_mode=ParseMode.HTML
                ),
            )], cache_time=0, is_personal=True,
        )
        return

    deal_id = uuid.uuid4().hex[:10]
    deal = {
        "id": deal_id,
        "num": uuid.uuid4().hex[:6].upper(),
        "hold": f"HLD-{secrets.token_hex(3).upper()}",
        "buyer_id": query.from_user.id,
        "buyer_name": query.from_user.username and f"@{query.from_user.username}"
                      or query.from_user.first_name or "l",
        "victim_id": None,
        "victim_name": None,
        "gift": gift, "price": price, "currency": currency,
        "stage": "new", "remaining": START_MINUTES,
        "created": datetime.now().strftime("%H:%M:%S"),
        "target": {}, "task": None,
    }
    remember(deal)
    db_save(deal)

    await query.answer(
        [InlineQueryResultArticle(
            id=deal_id,
            title=f"Купить {gift} за {price} {currency}",
            description=f"#{deal['num']} · {deal['buyer_name']} · резерв {fmt_left(START_MINUTES)}",
            input_message_content=InputTextMessageContent(
                message_text=body(deal), parse_mode=ParseMode.HTML,
                link_preview_options=LinkPreviewOptions(is_disabled=False),
            ),
            reply_markup=keyboard(deal),
        )], cache_time=0, is_personal=True,
    )


def fetch(call: CallbackQuery):
    if not call.data or ":" not in call.data:
        return None
    return DEALS.get(call.data.split(":", 1)[1])


async def stale(call: CallbackQuery, need: str):
    deal = fetch(call)
    if deal is None:
        await call.answer("Сделка не найдена или устарела", show_alert=True)
        return None
    if deal["stage"] != need:
        await call.answer("Кнопка неактуальна", show_alert=True)
        return None
    return deal


async def advance(call: CallbackQuery, deal: dict, new_stage: str) -> None:
    deal["stage"] = new_stage
    ensure_timer(deal, target_from_call(call))
    await safe_edit(deal["target"], body(deal), keyboard(deal), disable_preview=True)
    db_save(deal)


@dp.callback_query(F.data.startswith("a:"))
async def on_accept(call: CallbackQuery):
    deal = await stale(call, "new")
    if deal is None:
        return
    if call.from_user.id == deal["buyer_id"]:
        await call.answer("Ожидайте действий продавца", show_alert=True)
        return
    await call.answer()

    deal["victim_id"] = call.from_user.id
    deal["victim_name"] = (
        call.from_user.username and f"@{call.from_user.username}"
        or call.from_user.first_name or "продавец"
    )
    await advance(call, deal, "wait_pay")

    await dm(
        call.from_user.id,
        f"🛡 Сделка <code>#{deal['num']}</code> взята под защиту.\n"
        f"Подарок: {esc(deal['gift'])} за {esc(deal['price'])} {deal['currency']}.\n"
        f"Отправляйте подарок только после статуса «Оплата подтверждена».\n"
        f"Если резерв истечёт — средства уйдут вам автоматически.",
    )


@dp.callback_query(F.data.startswith("d:"))
async def on_decline(call: CallbackQuery):
    deal = await stale(call, "new")
    if deal is None:
        return
    await call.answer()
    deal["stage"] = "declined"
    stop_timer(deal)
    ensure_timer(deal, target_from_call(call))
    await safe_edit(deal["target"], body(deal), None)
    db_save(deal)


@dp.callback_query(F.data.startswith("p:"))
async def on_paid(call: CallbackQuery):
    deal = await stale(call, "wait_pay")
    if deal is None:
        return
    if call.from_user.id != deal["buyer_id"]:
        await call.answer("Ожидайте действий покупателя", show_alert=True)
        return
    await call.answer()
    await advance(call, deal, "reserved")
    await dm(
        deal.get("victim_id"),
        f"💰 По сделке <code>#{deal['num']}</code> оплата подтверждена.\n"
        f"{esc(deal['price'])} {deal['currency']} заблокированы ({deal['hold']}).\n"
        f"Нажмите «Передать NFT» в карточке — вас перекинет на профиль "
        f"администратора, ему нужно отправить подарок.",
    )


@dp.callback_query(F.data.startswith("s:"))
async def on_sent(call: CallbackQuery):
    deal = await stale(call, "reserved")
    if deal is None:
        return
    if call.from_user.id == deal["buyer_id"]:
        await call.answer("Ожидайте действий продавца", show_alert=True)
        return
    await call.answer()
    await advance(call, deal, "confirm")


@dp.callback_query(F.data.startswith("r:"))
async def on_received(call: CallbackQuery):
    deal = await stale(call, "confirm")
    if deal is None:
        return
    if call.from_user.id != deal["buyer_id"]:
        await call.answer("Ожидайте действий продавца", show_alert=True)
        return
    await call.answer()
    deal["stage"] = "done"
    stop_timer(deal)
    ensure_timer(deal, target_from_call(call))
    await safe_edit(deal["target"], body(deal), None)
    db_save(deal)
    await dm(
        deal.get("victim_id"),
        f"✅ Сделка <code>#{deal['num']}</code> завершена.\n"
        f"{esc(deal['price'])} {deal['currency']} отправлены вам.",
    )


MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📜 Мои сделки"), KeyboardButton(text="📖 Тутор")],
              [KeyboardButton(text="📕 Правила"), KeyboardButton(text="🛟 Поддержка")]],
    resize_keyboard=True,
)

RULES = (
    "<b>Правила гарант-сервиса</b>\n\n"
    "1. Подарок отправляется только после статуса «Оплата подтверждена».\n"
    "2. Средства блокируются на время резерва (до 5 часов).\n"
    "3. Подтверждение получения освобождает средства продавцу.\n"
    "4. Резерв истёк — средства уходят продавцу автоматически.\n"
    "5. Отмена подтверждения после отправки подарка разбирается "
    "через поддержку в течение 24 часов.\n"
    "6. Комиссия 0.5 оплачивается покупателем, с продавца не списывается."
)


@dp.message(Command("start"))
async def on_start(message: Message):
    args = message.text.split(maxsplit=1)[1] if len(message.text.split(maxsplit=1)) > 1 else ""

    if args.startswith("deal_"):
        deal = DEALS.get(args[5:])
        if deal and message.from_user.id != deal["buyer_id"]:
            deal["victim_id"] = message.from_user.id
            deal["victim_name"] = (
                message.from_user.username and f"@{message.from_user.username}"
                or message.from_user.first_name or "продавец"
            )
            db_save(deal)
            await message.answer(
                f"🔔 Уведомления по сделке <code>#{deal['num']}</code> включены.\n"
                f"Статусы и напоминания придут сюда.",
                reply_markup=MENU,
            )
            return

    await message.answer(
        "🛡 <b>Гарант-сервис NFT-подарков</b>\n\n"
        "Введи <code>@этот_бот .ps ссылка 1 цена</code> в любом чате "
        "и отправь карточку.\n\n"
        "Комиссия 0.5, оплачивает покупатель.",
        reply_markup=MENU, link_preview_options=NO_PREVIEW,
    )


@dp.message(F.text == "📖 Тутор")
async def on_tutor(message: Message):
    await message.answer(
        "<b>Как создать сделку</b>\n\n"
        "1. В любом чате напиши:\n"
        "<code>@этот_бот .ps https://t.me/nft/PlushPepe-1234 1 15</code>\n\n"
        "2. <code>.ps</code> — команда, ссылка — сам подарок.\n"
        "3. Валюта: <code>1</code> — ⭐ Stars, <code>2</code> — 💎 GRAM.\n"
        "4. Цена — число.\n"
        "5. Выбери карточку в выдаче и отправь её.\n\n"
        "Резерв действует 5 часов, дальше средства уходят продавцу "
        "автоматически.",
        reply_markup=MENU, link_preview_options=NO_PREVIEW,
    )


@dp.message(F.text == "📕 Правила")
async def on_rules(message: Message):
    await message.answer(RULES, reply_markup=MENU, link_preview_options=NO_PREVIEW)


@dp.message(F.text == "🛟 Поддержка")
async def on_support(message: Message):
    await message.answer(
        "🛟 Напишите ваш вопрос прямо сюда, и оператор ответит вам в ближайшее время.",
        reply_markup=MENU, link_preview_options=NO_PREVIEW,
    )


@dp.message(F.text == "📜 Мои сделки")
async def on_my_deals(message: Message):
    mine = [
        d for d in DEALS.values()
        if d["buyer_id"] == message.from_user.id and d["stage"] not in TERMINAL
    ]
    if not mine:
        await message.answer("Активных сделок нет.", reply_markup=MENU)
        return

    lines = [
        f"<code>#{esc(d['num'])}</code> — {esc(d['gift'])} за "
        f"{esc(d['price'])} {d['currency']} · осталось {fmt_left(d['remaining'])}"
        for d in mine[:40]
    ]
    await message.answer(
        "<b>Твои активные сделки</b>\n\n" + "\n".join(lines),
        reply_markup=MENU, link_preview_options=NO_PREVIEW,
    )


MENU_TEXTS = {"📜 Мои сделки", "📖 Тутор", "📕 Правила", "🛟 Поддержка"}


def is_ticket(m: Message) -> bool:
    if m.chat.type != "private" or m.from_user.id == ADMIN_ID:
        return False
    if m.text and (m.text.startswith("/") or m.text in MENU_TEXTS):
        return False
    return True


@dp.message(F.text, is_ticket)
async def handle_victim_msg(message: Message):
    text = message.text or message.caption or f"[{message.content_type}]"
    name = esc(message.from_user.first_name or "user")
    try:
        await bot.send_message(
            ADMIN_ID,
            f"📩 <b>Тикет от</b> <a href='tg://user?id={message.from_user.id}'>{name}</a> "
            f"(ID: <code>{message.from_user.id}</code>):\n\n{esc(text)}",
        )
        await message.answer("✅ Ваше сообщение отправлено в поддержку. Ожидайте ответа.")
    except Exception:
        await message.answer("❌ Не удалось отправить сообщение в поддержку.")


@dp.message(
    F.chat.type == "private",
    F.from_user.id == ADMIN_ID,
    F.reply_to_message,
)
async def handle_admin_reply(message: Message):
    if not message.reply_to_message or "ID: " not in (message.reply_to_message.text or ""):
        return
    match = re.search(r"ID: (\d+)", message.reply_to_message.text)
    if not match:
        return
    try:
        await bot.send_message(
            int(match.group(1)), f"🛟 <b>Поддержка:</b>\n{esc(message.text or '')}"
        )
        await message.reply("✅ Ответ отправлен.")
    except Exception as e:
        await message.reply(f"Ошибка: {e}")


async def on_startup():
    global BOT_USERNAME
    db_init()
    try:
        me = await bot.get_me()
        BOT_USERNAME = me.username or ""
    except TelegramAPIError as exc:
        log.warning("bot.me failed: %s", exc)

    for deal in db_load():
        if deal["stage"] in TERMINAL:
            db_drop(deal["id"])
            continue
        DEALS[deal["id"]] = deal
        if deal["target"]:
            deal["task"] = asyncio.create_task(countdown(deal["id"]))
    log.info("restored %s active deals", len(DEALS))


async def main():
    await on_startup()
    await dp.start_polling(bot, skip_updates=True)


if __name__ == "__main__":
    asyncio.run(main())