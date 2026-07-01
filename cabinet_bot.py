# -*- coding: utf-8 -*-
"""
cabinet_bot.py — бот «Личный кабинет» для трафферов и рекрутеров.

Функции:
- Роли: TRAFFER / RECRUITER (таблица cabinet_users)
- Для траффера: реф-ссылка, статистика, заявка на вывод
- Для рекрутера: список трафферов, агрегированная статистика, заявка на вывод
- Админ: кнопки «добавить траффера/рекрутера», «связать», сводка, заявки на вывод
- SQLite с WAL/timeout (совместная работа с основным ботом на одной БД)

Зависимости: pyTelegramBotAPI (telebot)
"""

import os
import sqlite3
import datetime as dt
from pathlib import Path
from typing import Optional, List

import telebot
from telebot import types

# === НАСТРОЙКИ ===
BOT_TOKEN = "8488815302:AAHhzUl-lx5xke32q46POjhsOhCxaiGLewk"          # <-- токен кабинет-бота
ADMIN_IDS = {660862362}                      # <-- твои Telegram ID (числа)

# Путь к БД (по умолчанию рядом с файлом; можно задать через REF_DB_PATH)
BASE_DIR = Path(__file__).resolve().parent
DB_PATH = os.getenv("REF_DB_PATH", str(BASE_DIR / "users.db"))

# Проценты
DEFAULT_TRAFFER_PERCENT = 20
RECRUITER_PERCENT = 10

bot = telebot.TeleBot(BOT_TOKEN, parse_mode=None)

# Состояния UI для админ-диалогов
_admin_ui_state = {}  # uid -> {"mode": "await_traf/await_rec/await_link"}


# ===== БАЗА / СХЕМА / КОННЕКТ =====
def _db():
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def _ensure_schema():
    with _db() as conn:
        # поле referrer_id в users (на случай, если его ещё нет)
        cur = conn.execute("PRAGMA table_info(users);")
        cols = [r[1] for r in cur.fetchall()]
        if "referrer_id" not in cols:
            try:
                conn.execute("ALTER TABLE users ADD COLUMN referrer_id INTEGER;")
            except Exception:
                pass

        # реф-таблицы
        conn.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER NOT NULL,
            referred_user_id INTEGER NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ref_payments (
            payment_id TEXT PRIMARY KEY,
            buyer_user_id INTEGER NOT NULL,
            amount_rub INTEGER NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL,
            succeeded_at TEXT
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ref_percents (
            referrer_id INTEGER PRIMARY KEY,
            percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 100)
        );
        """)

        # кабинет
        conn.execute("""
        CREATE TABLE IF NOT EXISTS cabinet_users (
            user_id INTEGER PRIMARY KEY,
            role TEXT NOT NULL CHECK(role IN ('TRAFFER','RECRUITER')),
            recruiter_id INTEGER
        );
        """)
        conn.execute("""
        CREATE TABLE IF NOT EXISTS payout_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('pending','approved','declined')),
            created_at TEXT NOT NULL,
            processed_at TEXT
        );
        """)
        conn.commit()


def _now() -> str:
    return dt.datetime.utcnow().isoformat()


# ===== УТИЛИТЫ =====
def _is_admin(uid: int) -> bool:
    return uid in ADMIN_IDS


def _get_role(uid: int) -> Optional[str]:
    with _db() as conn:
        cur = conn.execute("SELECT role FROM cabinet_users WHERE user_id=?", (uid,))
        row = cur.fetchone()
        return row[0] if row else None


def _get_traf_percent(uid: int) -> int:
    with _db() as conn:
        cur = conn.execute("SELECT percent FROM ref_percents WHERE referrer_id=?", (uid,))
        row = cur.fetchone()
        return int(row[0]) if row and row[0] else DEFAULT_TRAFFER_PERCENT


def _resolve_user_id(token: str) -> int:
    """
    Принимает '123456' или '@nickname'. Если @nickname — ищет в таблице users основного бота.
    Пользователь должен хотя бы раз писать основному боту, чтобы его username был в базе.
    """
    t = (token or "").strip()
    if t.isdigit():
        return int(t)
    uname = t.lstrip("@").lower()
    with _db() as conn:
        cur = conn.execute("SELECT user_id FROM users WHERE LOWER(username)=?", (uname,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Пользователь @{uname} не найден в базе (он должен написать основному боту хотя бы раз).")
        return int(row[0])


# ===== СТАТИСТИКА =====
def calc_traffer_stats(uid: int) -> dict:
    percent = _get_traf_percent(uid)
    with _db() as conn:
        cur = conn.execute("SELECT referred_user_id FROM referrals WHERE referrer_id=?", (uid,))
        refd = [r[0] for r in cur.fetchall()]
        invited = len(refd)
        if not refd:
            return {"invited": 0, "buyers": 0, "gmv": 0, "percent": percent, "earned": 0}
        marks = ",".join("?" for _ in refd)
        cur = conn.execute(f"""
            SELECT buyer_user_id, SUM(amount_rub)
              FROM ref_payments
             WHERE status='succeeded' AND buyer_user_id IN ({marks})
          GROUP BY buyer_user_id
        """, refd)
        rows = cur.fetchall()
        buyers = len(rows)
        gmv = sum(r[1] or 0 for r in rows)
        earned = round(gmv * percent / 100)
    return {"invited": invited, "buyers": buyers, "gmv": gmv, "percent": percent, "earned": earned}


def get_traffers_of_recruiter(rec_id: int) -> List[int]:
    with _db() as conn:
        cur = conn.execute("SELECT user_id FROM cabinet_users WHERE recruiter_id=? AND role='TRAFFER'", (rec_id,))
        return [r[0] for r in cur.fetchall()]


def calc_recruiter_stats(rec_id: int) -> dict:
    trafs = get_traffers_of_recruiter(rec_id)
    gmv, t_earned = 0, 0
    for t in trafs:
        s = calc_traffer_stats(t)
        gmv += s["gmv"]; t_earned += s["earned"]
    rec_earned = round(t_earned * RECRUITER_PERCENT / 100)
    return {
        "traffers": trafs,
        "gmv_total": gmv,
        "traffers_earned": t_earned,
        "percent": RECRUITER_PERCENT,
        "earned": rec_earned
    }


# ===== ВЫПЛАТЫ =====
def create_payout(uid: int, role: str, amount: int) -> int:
    with _db() as conn:
        conn.execute("""
            INSERT INTO payout_requests(user_id, role, amount, status, created_at)
            VALUES(?,?,?,?,?)
        """, (uid, role, amount, 'pending', _now()))
        conn.commit()
        cur = conn.execute("SELECT last_insert_rowid()")
        return int(cur.fetchone()[0])


def list_pending_payouts():
    with _db() as conn:
        cur = conn.execute("""
            SELECT id, user_id, role, amount, created_at
              FROM payout_requests
             WHERE status='pending'
             ORDER BY created_at ASC
        """)
        return cur.fetchall()


def update_payout(req_id: int, status: str) -> bool:
    with _db() as conn:
        cur = conn.execute("UPDATE payout_requests SET status=?, processed_at=? WHERE id=? AND status='pending'",
                           (status, _now(), req_id))
        conn.commit()
        return cur.rowcount > 0


# ===== КНОПКИ =====
def kb_cabinet(role: str):
    kb = types.InlineKeyboardMarkup(row_width=2)
    if role == "TRAFFER":
        kb.add(
            types.InlineKeyboardButton("📊 Статистика", callback_data="me_stats"),
            types.InlineKeyboardButton("🎟 Ссылка", callback_data="me_link"),
        )
        kb.add(types.InlineKeyboardButton("💸 Вывод", callback_data="me_payout"))
    else:
        kb.add(
            types.InlineKeyboardButton("📋 Трафферы", callback_data="rec_list"),
            types.InlineKeyboardButton("📊 Статистика", callback_data="rec_stats"),
        )
        kb.add(types.InlineKeyboardButton("💸 Вывод", callback_data="rec_payout"))
    return kb


def kb_admin_main():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("➕ Добавить траффера", callback_data="ad_ui_add_traf"),
        types.InlineKeyboardButton("➕ Добавить рекрутера", callback_data="ad_ui_add_rec"),
    )
    kb.add(
        types.InlineKeyboardButton("🔗 Связать траффера с рекрутером", callback_data="ad_ui_link"),
    )
    kb.add(
        types.InlineKeyboardButton("📈 Сводка по всем", callback_data="ad_stats_all"),
        types.InlineKeyboardButton("💵 Заявки на вывод", callback_data="ad_payouts"),
    )
    return kb


def kb_payout_req(req_id: int):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("✅ Одобрить", callback_data=f"ad_pay_ok_{req_id}"),
        types.InlineKeyboardButton("❌ Отклонить", callback_data=f"ad_pay_no_{req_id}"),
    )
    return kb


# ===== ПОЛЬЗОВАТЕЛИ =====
@bot.message_handler(commands=["start"])
def start_cmd(m):
    _ensure_schema()
    bot.send_message(m.chat.id, "👋 Привет! Это кабинет. Напиши /me для входа.")


@bot.message_handler(commands=["help"])
def help_cmd(m):
    bot.send_message(m.chat.id,
                     "Команды:\n/me — личный кабинет\n/admin — меню админа\n"
                     "/whoami — показать свой numeric ID (временно)")


@bot.message_handler(commands=["whoami"])
def whoami(m):
    bot.send_message(m.chat.id, f"Ваш ID: {m.from_user.id}")


@bot.message_handler(commands=["me"])
def me_cmd(m):
    role = _get_role(m.from_user.id)
    if not role:
        return bot.send_message(m.chat.id, "Тебя ещё не добавили. Обратись к администратору.")
    bot.send_message(m.chat.id, f"Твой кабинет ({role})", reply_markup=kb_cabinet(role))


@bot.callback_query_handler(func=lambda c: c.data in ("me_stats", "me_link", "me_payout", "rec_list", "rec_stats", "rec_payout"))
def me_router(c):
    role = _get_role(c.from_user.id)
    if not role:
        return bot.answer_callback_query(c.id, "Нет доступа")
    if c.data == "me_stats" and role == "TRAFFER":
        s = calc_traffer_stats(c.from_user.id)
        text = (f"📊 *Статистика*\nПриглашено: {s['invited']}\nПокупателей: {s['buyers']}\n"
                f"Оборот: {s['gmv']}₽\nПроцент: {s['percent']}%\nЗаработано: {s['earned']}₽")
        bot.send_message(c.message.chat.id, text, parse_mode="Markdown")
    elif c.data == "me_link" and role == "TRAFFER":
        bot.send_message(c.message.chat.id,
                         f"Твоя реферальная ссылка:\nhttps://t.me/TheRiddleoftheStars_bot?start=ref_{c.from_user.id}")
    elif c.data == "me_payout" and role == "TRAFFER":
        msg = bot.send_message(c.message.chat.id, "Введите сумму для вывода (₽):")
        bot.register_next_step_handler(msg, handle_payout_amount, "TRAFFER")
    elif c.data == "rec_list" and role == "RECRUITER":
        lst = get_traffers_of_recruiter(c.from_user.id)
        if not lst:
            return bot.send_message(c.message.chat.id, "Нет закреплённых трафферов.")
        out = ["📋 *Твои трафферы:*"]
        for t in lst:
            s = calc_traffer_stats(t)
            out.append(f"- {t}: заработок {s['earned']}₽ (оборот {s['gmv']}₽)")
        bot.send_message(c.message.chat.id, "\n".join(out), parse_mode="Markdown")
    elif c.data == "rec_stats" and role == "RECRUITER":
        s = calc_recruiter_stats(c.from_user.id)
        text = (f"📊 *Статистика рекрутера*\nТрафферов: {len(s['traffers'])}\n"
                f"Оборот трафика: {s['gmv_total']}₽\nЗаработок трафферов: {s['traffers_earned']}₽\n"
                f"Ваш %: {s['percent']}%\nВаш доход: {s['earned']}₽")
        bot.send_message(c.message.chat.id, text, parse_mode="Markdown")
    elif c.data == "rec_payout" and role == "RECRUITER":
        msg = bot.send_message(c.message.chat.id, "Введите сумму для вывода (₽):")
        bot.register_next_step_handler(msg, handle_payout_amount, "RECRUITER")
    try:
        bot.answer_callback_query(c.id)
    except Exception:
        pass


def handle_payout_amount(m, role):
    try:
        amount = int((m.text or "").strip()); assert amount > 0
    except Exception:
        return bot.send_message(m.chat.id, "Введите положительное целое число.")
    req_id = create_payout(m.from_user.id, role, amount)
    for adm in ADMIN_IDS:
        try:
            bot.send_message(adm,
                             f"💸 Заявка #{req_id} от {m.from_user.id} ({role}) на {amount}₽",
                             reply_markup=kb_payout_req(req_id))
        except Exception:
            pass
    bot.send_message(m.chat.id, f"✅ Заявка #{req_id} отправлена. Ожидайте подтверждения.")


# ===== ЧИСТЫЕ ОТПРАВЩИКИ (для команд и инлайн-кнопок) =====
def _send_stats_all(chat_id: int):
    with _db() as conn:
        cur = conn.execute("SELECT user_id, role, COALESCE(recruiter_id,0) FROM cabinet_users ORDER BY role, user_id")
        rows = cur.fetchall()
    if not rows:
        return bot.send_message(chat_id, "Кабинет пуст.")
    lines = ["📈 *Сводка*:\n"]
    for uid, role, rec in rows:
        if role == "TRAFFER":
            s = calc_traffer_stats(uid)
            lines.append(f"👤 T {uid}: пригл {s['invited']}, покуп {s['buyers']}, gmv {s['gmv']}₽, "
                         f"%{s['percent']}, заработано {s['earned']}₽, рекрутер {rec or '-'}")
        else:
            s = calc_recruiter_stats(uid)
            lines.append(f"🧩 R {uid}: трафферов {len(s['traffers'])}, gmv {s['gmv_total']}₽, "
                         f"доход трафферов {s['traffers_earned']}₽ → заработок {s['earned']}₽")
    bot.send_message(chat_id, "\n".join(lines), parse_mode="Markdown")


def _send_payouts(chat_id: int):
    pend = list_pending_payouts()
    if not pend:
        return bot.send_message(chat_id, "Ожидающих заявок нет.")
    for rid, uid, role, amount, created_at in pend:
        bot.send_message(
            chat_id,
            f"💸 Заявка #{rid}\nПользователь: {uid}\nРоль: {role}\nСумма: {amount}₽\nСоздана: {created_at}",
            reply_markup=kb_payout_req(rid)
        )


# ===== АДМИН-КОМАНДЫ =====
@bot.message_handler(commands=["admin"])
def admin_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    bot.send_message(m.chat.id, "Админ-панель", reply_markup=kb_admin_main())


@bot.message_handler(commands=["add_user"])
def add_user_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    try:
        parts = m.text.strip().split()
        uid = _resolve_user_id(parts[1])
        role = parts[2].upper()
        assert role in ("TRAFFER", "RECRUITER")
        rec_id = _resolve_user_id(parts[3]) if len(parts) > 3 and parts[3] else None
    except Exception as e:
        return bot.reply_to(m, f"Формат: /add_user <id|@user> <TRAFFER|RECRUITER> [recruiter_id]\nОшибка: {e}")
    with _db() as conn:
        conn.execute("""
            INSERT INTO cabinet_users(user_id, role, recruiter_id)
            VALUES(?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET role=excluded.role, recruiter_id=excluded.recruiter_id
        """, (uid, role, rec_id))
        conn.commit()
    bot.send_message(m.chat.id, f"✅ Пользователь {uid} добавлен как {role}.")


@bot.message_handler(commands=["set_role"])
def set_role_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    try:
        parts = m.text.strip().split()
        uid = _resolve_user_id(parts[1])
        role = parts[2].upper()
        assert role in ("TRAFFER", "RECRUITER")
    except Exception as e:
        return bot.reply_to(m, f"Формат: /set_role <id|@user> <TRAFFER|RECRUITER>\nОшибка: {e}")
    with _db() as conn:
        conn.execute("UPDATE cabinet_users SET role=? WHERE user_id=?", (role, uid))
        conn.commit()
    bot.send_message(m.chat.id, "Готово.")


@bot.message_handler(commands=["set_recruiter"])
def set_recruiter_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    try:
        parts = m.text.strip().split()
        traf_id = _resolve_user_id(parts[1])
        rec_id = _resolve_user_id(parts[2])
    except Exception as e:
        return bot.reply_to(m, f"Формат: /set_recruiter <traffer_id|@user> <recruiter_id|@user>\nОшибка: {e}")
    with _db() as conn:
        conn.execute("""
            INSERT INTO cabinet_users(user_id, role, recruiter_id)
            VALUES(?, 'TRAFFER', ?)
            ON CONFLICT(user_id) DO UPDATE SET recruiter_id=excluded.recruiter_id
        """, (traf_id, rec_id))
        conn.commit()
    bot.send_message(m.chat.id, "Готово.")


@bot.message_handler(commands=["set_percent"])
def set_percent_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    try:
        parts = m.text.strip().split()
        traf_id = _resolve_user_id(parts[1])
        percent = int(parts[2]); assert 1 <= percent <= 100
    except Exception as e:
        return bot.reply_to(m, f"Формат: /set_percent <traffer_id|@user> <1..100>\nОшибка: {e}")
    with _db() as conn:
        conn.execute("""
            INSERT INTO ref_percents(referrer_id, percent)
            VALUES(?,?)
            ON CONFLICT(referrer_id) DO UPDATE SET percent=excluded.percent
        """, (traf_id, percent))
        conn.commit()
    bot.send_message(m.chat.id, "Готово.")


@bot.message_handler(commands=["stats_all"])
def stats_all_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    _send_stats_all(m.chat.id)


@bot.message_handler(commands=["payouts"])
def payouts_cmd(m):
    if not _is_admin(m.from_user.id):
        return bot.reply_to(m, "⛔ Нет доступа.")
    _send_payouts(m.chat.id)


# ===== РОУТЕР АДМИН-КНОПОК (UI) =====
@bot.callback_query_handler(func=lambda c: c.data.startswith("ad_ui_") or c.data.startswith("ad_pay_") or c.data in ("ad_stats_all","ad_payouts"))
def admin_ui_router(c):
    if not _is_admin(c.from_user.id):
        try: bot.answer_callback_query(c.id, "⛔ Нет доступа", show_alert=True)
        except Exception: pass
        return

    d = c.data
    if d == "ad_stats_all":
        _send_stats_all(c.message.chat.id)
        try: bot.answer_callback_query(c.id)
        except Exception: pass
        return

    if d == "ad_payouts":
        _send_payouts(c.message.chat.id)
        try: bot.answer_callback_query(c.id)
        except Exception: pass
        return

    if d == "ad_ui_add_traf":
        _admin_ui_state[c.from_user.id] = {"mode": "await_traf"}
        bot.send_message(c.message.chat.id, "Пришлите **ID** траффера или `@username`:", parse_mode="Markdown")
    elif d == "ad_ui_add_rec":
        _admin_ui_state[c.from_user.id] = {"mode": "await_rec"}
        bot.send_message(c.message.chat.id, "Пришлите **ID** рекрутера или `@username`:", parse_mode="Markdown")
    elif d == "ad_ui_link":
        _admin_ui_state[c.from_user.id] = {"mode": "await_link"}
        bot.send_message(c.message.chat.id,
                         "Пришлите два значения через пробел: `<traffer_id|@user> <recruiter_id|@user>`",
                         parse_mode="Markdown")
    elif d.startswith("ad_pay_ok_"):
        rid = int(d.split("_")[-1])
        if update_payout(rid, "approved"):
            bot.edit_message_text("✅ Выплата одобрена", c.message.chat.id, c.message.message_id)
        else:
            bot.answer_callback_query(c.id, "Не удалось обновить", show_alert=True)
    elif d.startswith("ad_pay_no_"):
        rid = int(d.split("_")[-1])
        if update_payout(rid, "declined"):
            bot.edit_message_text("❌ Выплата отклонена", c.message.chat.id, c.message.message_id)
        else:
            bot.answer_callback_query(c.id, "Не удалось обновить", show_alert=True)

    try: bot.answer_callback_query(c.id)
    except Exception: pass


@bot.message_handler(func=lambda m: _is_admin(m.from_user.id) and _admin_ui_state.get(m.from_user.id))
def admin_ui_steps(m):
    state = _admin_ui_state.get(m.from_user.id, {})
    mode = state.get("mode")
    text = (m.text or "").strip()

    try:
        if mode == "await_traf":
            uid = _resolve_user_id(text)
            with _db() as conn:
                conn.execute("""
                    INSERT INTO cabinet_users(user_id, role, recruiter_id)
                    VALUES(?, 'TRAFFER', COALESCE((SELECT recruiter_id FROM cabinet_users WHERE user_id=?), NULL))
                    ON CONFLICT(user_id) DO UPDATE SET role='TRAFFER'
                """, (uid, uid))
                conn.commit()
            bot.reply_to(m, f"✅ Пользователь {uid} добавлен как TRAFFER.")
            _admin_ui_state.pop(m.from_user.id, None)
            return

        if mode == "await_rec":
            uid = _resolve_user_id(text)
            with _db() as conn:
                conn.execute("""
                    INSERT INTO cabinet_users(user_id, role, recruiter_id)
                    VALUES(?, 'RECRUITER', NULL)
                    ON CONFLICT(user_id) DO UPDATE SET role='RECRUITER', recruiter_id=NULL
                """, (uid,))
                conn.commit()
            bot.reply_to(m, f"✅ Пользователь {uid} добавлен как RECRUITER.")
            _admin_ui_state.pop(m.from_user.id, None)
            return

        if mode == "await_link":
            parts = text.split()
            if len(parts) != 2:
                return bot.reply_to(m, "Нужно два значения: `<traffer_id|@user> <recruiter_id|@user>`")
            traf_id = _resolve_user_id(parts[0])
            rec_id = _resolve_user_id(parts[1])
            with _db() as conn:
                conn.execute("""
                    INSERT INTO cabinet_users(user_id, role, recruiter_id)
                    VALUES(?, 'TRAFFER', ?)
                    ON CONFLICT(user_id) DO UPDATE SET recruiter_id=excluded.recruiter_id
                """, (traf_id, rec_id))
                conn.commit()
            bot.reply_to(m, f"🔗 Связано: TRAFFER {traf_id} → RECRUITER {rec_id}.")
            _admin_ui_state.pop(m.from_user.id, None)
            return

        _admin_ui_state.pop(m.from_user.id, None)
        bot.reply_to(m, "Диалог сброшен. Открой /admin ещё раз.")

    except ValueError as ve:
        bot.reply_to(m, f"Ошибка: {ve}")
    except Exception as e:
        bot.reply_to(m, f"Не удалось выполнить: {e}")
        _admin_ui_state.pop(m.from_user.id, None)


# ===== ИНИЦИАЛИЗАЦИЯ КОМАНД (для меню Telegram) =====
def _set_bot_commands():
    try:
        bot.set_my_commands([
            (types.BotCommand('start', 'Запуск')),
            (types.BotCommand('me', 'Личный кабинет')),
            (types.BotCommand('help', 'Помощь')),
            (types.BotCommand('admin', 'Админ-меню')),
            (types.BotCommand('add_user', 'Добавить пользователя')),
            (types.BotCommand('set_role', 'Назначить роль')),
            (types.BotCommand('set_recruiter', 'Привязать траффера к рекрутеру')),
            (types.BotCommand('set_percent', 'Процент траффера')),
            (types.BotCommand('stats_all', 'Сводка по всем')),
            (types.BotCommand('payouts', 'Заявки на вывод')),
        ])
    except Exception:
        pass


# ===== RUN =====
if __name__ == "__main__":
    _ensure_schema()
    _set_bot_commands()
    print(f"📂 Используется база: {DB_PATH}")
    try:
        bot.polling(none_stop=True)
    except Exception as e:
        print("Polling error:", e)
