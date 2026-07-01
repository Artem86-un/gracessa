# -*- coding: utf-8 -*-
"""
referral_system.py — модуль реферальной системы.

Что умеет:
- Deep-link ?start=ref_<user_id> → временно запоминаем реферера
- При первой регистрации фиксируем связь в users.referrer_id и таблице referrals
- Учёт платежей: ref_payments (pending → succeeded)
- Подсчёт статистики: приглашено, покупатели, оборот (GMV), заработок траффера
- Персональные проценты трафферов (ref_percents), дефолт = DEFAULT_REF_PERCENT
- Уведомления в канал о новых рефералах и реф-покупках
- Команды: /ref (ссылка), /reftop (топ), /refstats (моя статистика)

Интеграция в main.py:
    from referral_system import (
        init_referrals, handle_start_ref, handle_new_user,
        ref_register_payment, ref_payment_succeeded,
    )
    init_referrals(bot, channel_id=-100..., bot_username="TheRiddleoftheStars_bot")
    # В /start в самом начале:
    handle_start_ref(message)
    # После фактического добавления юзера в БД:
    handle_new_user(message.chat.id, message.from_user.username)
    # После создания платежа:
    ref_register_payment(user_id, payment_id, amount_rub)
    # При подтверждении оплаты (ручной/авто):
    ref_payment_succeeded(payment_id)
"""

import os
import sqlite3
import datetime as dt
from typing import Optional, List, Dict, Tuple

# Эти переменные будут установлены init_referrals(...)
CHANNEL_ID_STATS: Optional[int] = None
BOT_USERNAME: Optional[str] = None
bot_instance = None

# Путь к базе (по умолчанию — users.db рядом с основным кодом)
DB_PATH = os.getenv("REF_DB_PATH", os.path.join(os.path.dirname(__file__), "users.db"))

# Настройки процентов
DEFAULT_REF_PERCENT = 20  # % траффера по умолчанию

# Временное хранилище referrer_id по user_id до регистрации
_pending_refs: Dict[int, int] = {}


# ============== БАЗА/СХЕМА/СОЕДИНЕНИЕ ==============
def _db() -> sqlite3.Connection:
    """Соединение с безопасными PRAGMA (для параллельной работы двух ботов)."""
    conn = sqlite3.connect(DB_PATH, timeout=30, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def _ensure_schema():
    """Гарантирует наличие всех нужных таблиц/полей."""
    with _db() as conn:
        # поле referrer_id в users
        cur = conn.execute("PRAGMA table_info(users);")
        cols = [r[1] for r in cur.fetchall()]
        if "referrer_id" not in cols:
            try:
                conn.execute("ALTER TABLE users ADD COLUMN referrer_id INTEGER;")
            except Exception:
                pass

        # регистрации рефералов
        conn.execute("""
        CREATE TABLE IF NOT EXISTS referrals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            referrer_id INTEGER NOT NULL,
            referred_user_id INTEGER NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );
        """)
        # платежи рефералов
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ref_payments (
            payment_id TEXT PRIMARY KEY,
            buyer_user_id INTEGER NOT NULL,
            amount_rub INTEGER NOT NULL,
            status TEXT NOT NULL,            -- 'pending' | 'succeeded'
            created_at TEXT NOT NULL,
            succeeded_at TEXT
        );
        """)
        # персональные проценты трафферов
        conn.execute("""
        CREATE TABLE IF NOT EXISTS ref_percents (
            referrer_id INTEGER PRIMARY KEY,
            percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 100)
        );
        """)
        conn.commit()


def _now() -> str:
    return dt.datetime.utcnow().isoformat()


# ============== ВСПОМОГАТЕЛЬНЫЕ ==============
def _add_referral(referrer_id: int, referred_id: int):
    """Фиксируем связь (если не была) и заполняем users.referrer_id при необходимости."""
    if not referrer_id or referrer_id == referred_id:
        return
    with _db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO referrals(referrer_id, referred_user_id, created_at) VALUES(?,?,?)",
            (referrer_id, referred_id, _now()),
        )
        conn.execute("""
            UPDATE users
               SET referrer_id=COALESCE(referrer_id, ?)
             WHERE user_id=? AND (referrer_id IS NULL OR referrer_id=0)
        """, (referrer_id, referred_id))
        conn.commit()


def _get_referrer_for_user(user_id: int) -> Optional[int]:
    with _db() as conn:
        cur = conn.execute("SELECT referrer_id FROM users WHERE user_id=?", (user_id,))
        row = cur.fetchone()
        return int(row[0]) if row and row[0] else None


def _get_percent_for_referrer(referrer_id: int) -> int:
    with _db() as conn:
        cur = conn.execute("SELECT percent FROM ref_percents WHERE referrer_id=?", (referrer_id,))
        row = cur.fetchone()
        if row and row[0]:
            return int(row[0])
    return DEFAULT_REF_PERCENT


def _get_ref_count(referrer_id: int) -> int:
    with _db() as conn:
        cur = conn.execute("SELECT COUNT(*) FROM referrals WHERE referrer_id=?", (referrer_id,))
        return int(cur.fetchone()[0] or 0)


def _get_top_referrers(limit: int = 10) -> List[Tuple[int, int]]:
    with _db() as conn:
        cur = conn.execute("""
            SELECT referrer_id, COUNT(*) as cnt
              FROM referrals
          GROUP BY referrer_id
          ORDER BY cnt DESC
             LIMIT ?
        """, (limit,))
        return [(int(r[0]), int(r[1])) for r in cur.fetchall()]


# ============== ПУБЛИЧНЫЕ API ==============
def init_referrals(bot, channel_id: int, bot_username: str):
    """
    Инициализация модуля (вызвать один раз).
    """
    global CHANNEL_ID_STATS, BOT_USERNAME, bot_instance
    bot_instance = bot
    CHANNEL_ID_STATS = channel_id
    BOT_USERNAME = bot_username
    _ensure_schema()
    _register_commands(bot)


def handle_start_ref(message):
    """
    Считать deep-link /start ref_123 и временно запомнить реферера до регистрации.
    """
    try:
        txt = (message.text or "").strip()
        parts = txt.split()
        if len(parts) > 1 and parts[1].startswith("ref_"):
            ref_id = int(parts[1].split("_")[1])
            if ref_id != message.from_user.id:
                _pending_refs[message.from_user.id] = ref_id
                print(f"[REF] user {message.from_user.id} via {ref_id}")
    except Exception as e:
        print("handle_start_ref error:", e)


def handle_new_user(user_id: int, username: Optional[str] = None):
    """
    Вызови сразу после фактической регистрации/добавления пользователя в БД.
    Если есть отложенный ref_id — закрепит и уведомит канал.
    """
    ref_id = _pending_refs.pop(user_id, None)
    if not ref_id:
        return
    _add_referral(ref_id, user_id)
    total = _get_ref_count(ref_id)
    text = (f"📢 *Новый реферал!* Пользователь {username or user_id} зарегистрировался.\n"
            f"👤 Пригласивший: [{ref_id}](tg://user?id={ref_id})\n"
            f"Всего рефералов: *{total}*")
    try:
        bot_instance.send_message(CHANNEL_ID_STATS, text, parse_mode="Markdown")
    except Exception as e:
        print("channel send error (new ref):", e)


def ref_register_payment(user_id: int, payment_id: str, amount_rub: int):
    """
    Логируем созданный платеж в статусе 'pending'.
    Вызов — сразу после create(...) у платёжки.
    """
    with _db() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO ref_payments(payment_id, buyer_user_id, amount_rub, status, created_at)
            VALUES(?,?,?,?,?)
        """, (payment_id, user_id, int(amount_rub), 'pending', _now()))
        conn.commit()


def ref_payment_succeeded(payment_id: str):
    """
    Перевести платёж в 'succeeded' и уведомить канал (если есть реферер).
    Вызов — при успешной оплате (ручная/авто).
    """
    with _db() as conn:
        cur = conn.execute("SELECT buyer_user_id, amount_rub, status FROM ref_payments WHERE payment_id=?", (payment_id,))
        row = cur.fetchone()
        if not row:
            return
        buyer_id, amount_rub, status = int(row[0]), int(row[1]), row[2]
        if status == 'succeeded':
            return  # уже помечен

        conn.execute("""
            UPDATE ref_payments
               SET status='succeeded', succeeded_at=?
             WHERE payment_id=?
        """, (_now(), payment_id))
        conn.commit()

    # после фикса — считаем вознаграждение
    ref_id = _get_referrer_for_user(buyer_id)
    if not ref_id:
        return  # пользователь не реферал

    percent = _get_percent_for_referrer(ref_id)
    earned = round(amount_rub * percent / 100)

    msg = (f"💸 *Реферальная покупка*\n"
           f"Покупатель: [{buyer_id}](tg://user?id={buyer_id})\n"
           f"Сумма: *{amount_rub}₽*\n"
           f"Реферер: [{ref_id}](tg://user?id={ref_id}) • {percent}% → *+{earned}₽*")
    try:
        bot_instance.send_message(CHANNEL_ID_STATS, msg, parse_mode="Markdown")
    except Exception as e:
        print("channel send error (purchase):", e)


def get_user_ref_stats(referrer_id: int) -> Dict[str, int]:
    """
    Возвращает статистику траффера:
      invited  — сколько привёл
      buyers   — сколько из них купили хоть раз
      gmv      — сумма оплат их покупок (₽)
      percent  — персональный % траффера
      earned   — заработано (₽)
    """
    percent = _get_percent_for_referrer(referrer_id)
    with _db() as conn:
        cur = conn.execute("SELECT referred_user_id FROM referrals WHERE referrer_id=?", (referrer_id,))
        referred = [int(r[0]) for r in cur.fetchall()]
        invited = len(referred)
        if not referred:
            return {"invited": 0, "buyers": 0, "gmv": 0, "percent": percent, "earned": 0}

        marks = ",".join("?" for _ in referred)
        cur = conn.execute(f"""
            SELECT buyer_user_id, SUM(amount_rub) as total
              FROM ref_payments
             WHERE status='succeeded' AND buyer_user_id IN ({marks})
          GROUP BY buyer_user_id
        """, referred)
        rows = cur.fetchall()
        buyers = len(rows)
        gmv = sum(int(r[1] or 0) for r in rows)
        earned = round(gmv * percent / 100)
    return {"invited": invited, "buyers": buyers, "gmv": gmv, "percent": percent, "earned": earned}


# ============== КОМАНДЫ БОТА (необязательны, но удобны) ==============
def _register_commands(bot):
    @bot.message_handler(commands=["ref"])
    def cmd_ref(message):
        try:
            link = f"https://t.me/{BOT_USERNAME}?start=ref_{message.from_user.id}"
            cnt = _get_ref_count(message.from_user.id)
            bot.send_message(message.chat.id, f"✨ Ваша реферальная ссылка:\n{link}\n\n👥 Приглашено: {cnt}")
        except Exception as e:
            print("/ref error:", e)

    @bot.message_handler(commands=["reftop"])
    def cmd_reftop(message):
        try:
            rows = _get_top_referrers()
            if not rows:
                return bot.send_message(message.chat.id, "Пока нет данных.")
            text = "🏆 *ТОП рефоводов*\n\n"
            for i, (rid, cnt) in enumerate(rows, 1):
                text += f"{i}. [ID {rid}](tg://user?id={rid}) — {cnt}\n"
            bot.send_message(message.chat.id, text, parse_mode="Markdown")
        except Exception as e:
            print("/reftop error:", e)

    @bot.message_handler(commands=["refstats"])
    def cmd_refstats(message):
        try:
            st = get_user_ref_stats(message.from_user.id)
            text = (f"📊 *Ваша статистика*\n\n"
                    f"Приглашено: *{st['invited']}*\n"
                    f"Покупателей: *{st['buyers']}*\n"
                    f"Оборот (GMV): *{st['gmv']}₽*\n"
                    f"Ваш процент: *{st['percent']}%*\n"
                    f"Заработано: *{st['earned']}₽*")
            bot.send_message(message.chat.id, text, parse_mode="Markdown")
        except Exception as e:
            print("/refstats error:", e)
