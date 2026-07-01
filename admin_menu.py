# -*- coding: utf-8 -*-
"""
Админ-меню для бота:
- /admin — открыть меню админа
Разделы:
  • 📣 Добавить пост — рассылка всем пользователям
  • 🎟 Управлять скидками — CRUD купонов (code, percent, expiry, active)
  • 📈 Рефералы — проценты трафферов и CSV-отчёты

Интеграция в main.py:
    from admin_menu import init_admin, get_active_discount_percent
    init_admin(bot)  # вызови после создания bot
"""

import sqlite3
import datetime as dt
import io
import csv
from telebot import types
from typing import Optional, Tuple

# === НАСТРОЙКИ ===
ADMIN_IDS = {660862362}  # добавь сюда свои ID через запятую
DB_PATH = 'users.db'

# Состояния пошаговых сценариев
_admin_state = {}          # uid -> {"mode": "...", "...": ...}
_last_admin_menu_msg = {}  # uid -> message_id (опционально)

# Анти-двойной клик по рассылке
_last_broadcast = {}  # uid -> (text_hash, ts)


# ============ БАЗА / ТАБЛИЦЫ ============

def _db():
    return sqlite3.connect(DB_PATH)

def _ensure_users_referrer_column():
    with _db() as conn:
        cur = conn.execute("PRAGMA table_info(users);")
        cols = [r[1] for r in cur.fetchall()]
        if 'referrer_id' not in cols:
            try:
                conn.execute("ALTER TABLE users ADD COLUMN referrer_id INTEGER;")
            except Exception:
                pass
        conn.commit()

def _ensure_discounts_table():
    with _db() as conn:
        conn.execute("""
        CREATE TABLE IF NOT EXISTS discounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            percent INTEGER NOT NULL CHECK(percent BETWEEN 1 AND 100),
            expires_at TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        """)
        conn.commit()

def _ensure_referral_tables():
    _ensure_users_referrer_column()
    with _db() as conn:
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
        conn.commit()

def _fmt_date(s):
    return "—" if not s else s.replace("T", " ").split(".")[0]

def _now_iso():
    return dt.datetime.utcnow().isoformat()

def _get_discounts():
    _ensure_discounts_table()
    with _db() as conn:
        cur = conn.execute("SELECT id, code, percent, expires_at, active, created_at FROM discounts ORDER BY id DESC")
        return cur.fetchall()

def _add_discount(code: str, percent: int, days_valid: Optional[int]):
    _ensure_discounts_table()
    expires_at = None
    if days_valid and days_valid > 0:
        expires_at = (dt.datetime.utcnow() + dt.timedelta(days=days_valid)).isoformat()
    with _db() as conn:
        conn.execute(
            "INSERT INTO discounts(code, percent, expires_at, active, created_at) VALUES(?,?,?,?,?)",
            (code.upper(), percent, expires_at, 1, _now_iso())
        )
        conn.commit()

def _toggle_discount(discount_id: int):
    _ensure_discounts_table()
    with _db() as conn:
        cur = conn.execute("SELECT active FROM discounts WHERE id=?", (discount_id,))
        row = cur.fetchone()
        if not row:
            return False
        new_val = 0 if row[0] == 1 else 1
        conn.execute("UPDATE discounts SET active=? WHERE id=?", (new_val, discount_id))
        conn.commit()
        return True

def _delete_discount(discount_id: int):
    _ensure_discounts_table()
    with _db() as conn:
        conn.execute("DELETE FROM discounts WHERE id=?", (discount_id,))
        conn.commit()

def _dedupe_users_table():
    with _db() as conn:
        conn.execute("""
            DELETE FROM users
            WHERE rowid NOT IN (
                SELECT MIN(rowid) FROM users GROUP BY user_id
            )
        """)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_userid ON users(user_id)")
        conn.commit()

def _get_users():
    with _db() as conn:
        cur = conn.execute("SELECT DISTINCT user_id FROM users")
        return [r[0] for r in cur.fetchall()]


# ============ ОТРИСОВКА МЕНЮ ============

def _admin_keyboard():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("📣 Добавить пост", callback_data="admin_add_post"),
        types.InlineKeyboardButton("🎟 Управлять скидками", callback_data="admin_discounts"),
    )
    kb.add(
        types.InlineKeyboardButton("📈 Рефералы", callback_data="admin_referrals"),
    )
    kb.add(types.InlineKeyboardButton("⏪ Выйти", callback_data="admin_exit"))
    return kb

def _discounts_keyboard(rows):
    kb = types.InlineKeyboardMarkup(row_width=3)
    for rid, code, percent, _, active, _ in rows:
        status = "✅" if active == 1 else "🚫"
        kb.add(
            types.InlineKeyboardButton(f"{status} {code} {percent}%", callback_data=f"admin_disc_nop_{rid}"),
            types.InlineKeyboardButton("🔄", callback_data=f"admin_disc_toggle_{rid}"),
            types.InlineKeyboardButton("🗑", callback_data=f"admin_disc_delete_{rid}"),
        )
    kb.add(
        types.InlineKeyboardButton("➕ Добавить", callback_data="admin_disc_add"),
        types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_back")
    )
    return kb

def _render_discounts_text(rows):
    if not rows:
        return "🎟 Скидки\n\nПока нет купонов."
    lines = ["🎟 Скидки\n"]
    for rid, code, percent, expires_at, active, created_at in rows:
        status = "активен" if active == 1 else "выключен"
        lines.append(f"#{rid} — {code} ({percent}%) • до: {_fmt_date(expires_at)} • {status}")
    return "\n".join(lines)

def _referrals_keyboard():
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎯 Проценты", callback_data="admin_ref_percents"),
        types.InlineKeyboardButton("📄 CSV отчёт", callback_data="admin_ref_csv"),
    )
    kb.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="admin_back"))
    return kb


# ============ ПРОЦЕНТЫ РЕФЕРАЛОВ ============

def _get_ref_percent(referrer_id: int) -> Optional[int]:
    _ensure_referral_tables()
    with _db() as conn:
        cur = conn.execute("SELECT percent FROM ref_percents WHERE referrer_id=?", (referrer_id,))
        row = cur.fetchone()
        return int(row[0]) if row and row[0] is not None else None

def _set_ref_percent(referrer_id: int, percent: int):
    _ensure_referral_tables()
    with _db() as conn:
        conn.execute("""
            INSERT INTO ref_percents(referrer_id, percent)
            VALUES(?,?)
            ON CONFLICT(referrer_id) DO UPDATE SET percent=excluded.percent
        """, (referrer_id, percent))
        conn.commit()


# ============ CSV ОТЧЁТ ============

def _generate_ref_csv(start_date: str, end_date: str) -> io.BytesIO:
    """
    Генерирует CSV по успешным реф-платежам, попавшим в диапазон [start, end] по succeeded_at (UTC).
    Колонки: payment_id, buyer_user_id, amount_rub, succeeded_at, referrer_id, ref_percent, earned
    """
    _ensure_referral_tables()

    # валидация дат
    try:
        start_dt = dt.datetime.strptime(start_date, "%Y-%m-%d")
        end_dt = dt.datetime.strptime(end_date, "%Y-%m-%d")
        if end_dt < start_dt:
            raise ValueError
    except Exception:
        raise ValueError("Некорректные даты. Нужен формат YYYY-MM-DD, и конец не раньше начала.")

    start_iso = start_dt.isoformat()
    end_iso = (end_dt + dt.timedelta(days=1)).isoformat()  # включительно по дате

    with _db() as conn:
        # Берём успешные платежи за период
        cur = conn.execute("""
            SELECT payment_id, buyer_user_id, amount_rub, succeeded_at
              FROM ref_payments
             WHERE status='succeeded' AND succeeded_at >= ? AND succeeded_at < ?
             ORDER BY succeeded_at ASC
        """, (start_iso, end_iso))
        payments = cur.fetchall()

        # Загружаем проценты
        cur = conn.execute("SELECT referrer_id, percent FROM ref_percents")
        perc_map = {r[0]: r[1] for r in cur.fetchall()}

        # Для каждого платежа ищем реферера у buyer_user_id
        out = io.StringIO()
        writer = csv.writer(out, lineterminator='\n')
        writer.writerow(["payment_id", "buyer_user_id", "amount_rub", "succeeded_at",
                         "referrer_id", "ref_percent", "earned"])

        for payment_id, buyer_id, amount, succ_at in payments:
            # достаём реферера из users
            cur = conn.execute("SELECT referrer_id FROM users WHERE user_id=?", (buyer_id,))
            row = cur.fetchone()
            referrer_id = row[0] if row and row[0] else None
            if not referrer_id:
                continue  # не реф — можно включать/исключать по желанию

            # персональный процент или None
            ref_percent = perc_map.get(referrer_id)
            if ref_percent is None:
                # если в таблице нет персонального процента — считаем 20% по умолчанию
                ref_percent = 20
            earned = round((amount or 0) * ref_percent / 100)

            writer.writerow([payment_id, buyer_id, amount, succ_at, referrer_id, ref_percent, earned])

        data = out.getvalue().encode('utf-8-sig')
        bio = io.BytesIO(data)
        bio.name = f"ref_report_{start_date}_{end_date}.csv"
        bio.seek(0)
        return bio


# ============ ИНИЦИАЛИЗАЦИЯ ХЕНДЛЕРОВ ============

def _is_admin(message_or_call):
    uid = message_or_call.from_user.id
    return uid in ADMIN_IDS

def init_admin(bot):
    """Вызывается из main.py после создания bot"""
    _ensure_discounts_table()
    _ensure_referral_tables()

    # --- Команда /admin
    @bot.message_handler(commands=["admin"])
    def admin_entry(message):
        if not _is_admin(message):
            return bot.reply_to(message, "⛔ Доступ запрещён.")
        text = "🛠 Админ-панель\nВыберите действие:"
        msg = bot.send_message(message.chat.id, text, reply_markup=_admin_keyboard())
        _last_admin_menu_msg[message.from_user.id] = msg.message_id

    # --- Глобальный роутер кнопок
    @bot.callback_query_handler(func=lambda call: call.data.startswith("admin_"))
    def admin_router(call):
        if not _is_admin(call):
            try:
                bot.answer_callback_query(call.id, "⛔ Нет доступа", show_alert=True)
            except Exception:
                pass
            return

        uid = call.from_user.id
        data = call.data

        def _edit(text, kb):
            try:
                bot.edit_message_text(
                    text, call.message.chat.id, call.message.message_id,
                    reply_markup=kb, parse_mode=None
                )
            except Exception:
                m = bot.send_message(call.message.chat.id, text, reply_markup=kb)
                _last_admin_menu_msg[uid] = m.message_id

        # Базовая навигация
        if data in ("admin_back", "admin_exit"):
            _admin_state.pop(uid, None)
            _edit("🛠 Админ-панель\nВыберите действие:", _admin_keyboard())
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        # --- Рассылки
        if data == "admin_add_post":
            _admin_state[uid] = {"mode": "post_wait_text"}
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            bot.send_message(call.message.chat.id, "✍️ Отправьте текст поста (только текст).")
            return

        if data == "admin_post_send_all":
            # обработка здесь, чтобы не перехватывался другим хендлером
            state = _admin_state.get(uid, {})
            text = state.get("post_text")
            if state.get("mode") != "post_preview" or not text:
                try:
                    bot.answer_callback_query(call.id, "Нет текста поста", show_alert=True)
                except Exception:
                    pass
                return

            import time, hashlib
            h = hashlib.sha256(text.encode('utf-8')).hexdigest()
            prev = _last_broadcast.get(uid)
            now = time.time()
            if prev and prev[0] == h and (now - prev[1]) < 10:
                try:
                    bot.answer_callback_query(call.id, "Уже отправлено", show_alert=True)
                except Exception:
                    pass
                return
            _last_broadcast[uid] = (h, now)

            _dedupe_users_table()
            users = _get_users()
            sent, failed = 0, 0
            for u in users:
                try:
                    bot.send_message(u, text)
                    sent += 1
                except Exception:
                    failed += 1

            _admin_state.pop(uid, None)
            try:
                bot.answer_callback_query(call.id, f"Готово: отправлено {sent}, ошибок {failed}")
            except Exception:
                pass
            _edit("🛠 Админ-панель\nВыберите действие:", _admin_keyboard())
            return

        # --- Скидки
        if data == "admin_discounts":
            rows = _get_discounts()
            _edit(_render_discounts_text(rows), _discounts_keyboard(rows))
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        if data == "admin_disc_add":
            _admin_state[uid] = {"mode": "disc_wait_code"}
            bot.send_message(call.message.chat.id, "Введите код скидки (например, MAGIC10).")
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        if data.startswith("admin_disc_toggle_"):
            rid = int(data.split("_")[-1])
            ok = _toggle_discount(rid)
            rows = _get_discounts()
            _edit(_render_discounts_text(rows), _discounts_keyboard(rows))
            bot.answer_callback_query(call.id, "Готово" if ok else "Не найдено")
            return

        if data.startswith("admin_disc_delete_"):
            rid = int(data.split("_")[-1])
            _delete_discount(rid)
            rows = _get_discounts()
            _edit(_render_discounts_text(rows), _discounts_keyboard(rows))
            bot.answer_callback_query(call.id, "Удалено")
            return

        if data.startswith("admin_disc_nop_"):
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        # --- РЕФЕРАЛЫ (меню)
        if data == "admin_referrals":
            text = "📈 Рефералы\n— Настрой проценты трафферов и выгружай отчёты."
            _edit(text, _referrals_keyboard())
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        # --- Проценты: запрос данных
        if data == "admin_ref_percents":
            _admin_state[uid] = {"mode": "ref_percent_wait"}
            bot.send_message(call.message.chat.id,
                             "Введите referrer_id и процент через пробел (например: `660862362 25`).\n"
                             "Повторный ввод перезапишет процент.",
                             parse_mode="Markdown")
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

        # --- CSV: запрос периода
        if data == "admin_ref_csv":
            _admin_state[uid] = {"mode": "ref_csv_wait_period"}
            bot.send_message(call.message.chat.id,
                             "Укажите период в формате `YYYY-MM-DD YYYY-MM-DD` (начало и конец, включительно).",
                             parse_mode="Markdown")
            try:
                bot.answer_callback_query(call.id)
            except Exception:
                pass
            return

    # --- Пошаговые ответы (состояния) ---
    @bot.message_handler(func=lambda m: _is_admin(m) and _admin_state.get(m.from_user.id, {}).get("mode") is not None)
    def admin_steps(message):
        uid = message.from_user.id
        state = _admin_state.get(uid, {})

        # === Добавление поста ===
        if state.get("mode") == "post_wait_text":
            text = (message.text or "").strip()
            if not text:
                return bot.reply_to(message, "Текст пустой. Пришлите обычный текст.")
            kb = types.InlineKeyboardMarkup()
            kb.add(
                types.InlineKeyboardButton("🚀 Отправить всем", callback_data="admin_post_send_all"),
                types.InlineKeyboardButton("❌ Отмена", callback_data="admin_back")
            )
            bot.send_message(message.chat.id, f"📄 Предпросмотр:\n\n{text}", reply_markup=kb)
            state["mode"] = "post_preview"
            state["post_text"] = text
            _admin_state[uid] = state
            return

        if state.get("mode") == "post_preview":
            return  # клики обрабатываются в router

        # === Добавление скидки ===
        if state.get("mode") == "disc_wait_code":
            code = (message.text or "").strip().upper()
            if not code or " " in code or len(code) > 32:
                return bot.reply_to(message, "Некорректный код. Буквы/цифры без пробелов, до 32 символов.")
            state["code"] = code
            state["mode"] = "disc_wait_percent"
            _admin_state[uid] = state
            return bot.send_message(message.chat.id, "Введите процент скидки (1–100):")

        if state.get("mode") == "disc_wait_percent":
            try:
                percent = int((message.text or "").strip())
                assert 1 <= percent <= 100
            except Exception:
                return bot.reply_to(message, "Нужно целое число 1–100.")
            state["percent"] = percent
            state["mode"] = "disc_wait_days"
            _admin_state[uid] = state
            return bot.send_message(message.chat.id, "Сколько дней действует скидка? (0 — без срока)")

        if state.get("mode") == "disc_wait_days":
            try:
                days = int((message.text or "").strip()); assert days >= 0
            except Exception:
                return bot.reply_to(message, "Нужно неотрицательное целое число.")
            try:
                _add_discount(state["code"], state["percent"], days if days > 0 else None)
            except sqlite3.IntegrityError:
                _admin_state.pop(uid, None)
                return bot.send_message(message.chat.id, "❗ Такой код уже существует.")
            _admin_state.pop(uid, None)
            rows = _get_discounts()
            bot.send_message(message.chat.id, "✅ Скидка добавлена.")
            kb = _discounts_keyboard(rows)
            bot.send_message(message.chat.id, _render_discounts_text(rows), reply_markup=kb)
            return

        # === Рефералы: проценты ===
        if state.get("mode") == "ref_percent_wait":
            raw = (message.text or "").strip()
            try:
                ref_id_s, percent_s = raw.split()
                ref_id = int(ref_id_s); percent = int(percent_s)
                assert 1 <= percent <= 100
            except Exception:
                return bot.reply_to(message, "Формат: `referrer_id percent`, где percent 1–100.", parse_mode="Markdown")
            _set_ref_percent(ref_id, percent)
            _admin_state.pop(uid, None)
            bot.send_message(message.chat.id, f"✅ Процент для {ref_id} установлен: {percent}%")
            return

        # === Рефералы: CSV период ===
        if state.get("mode") == "ref_csv_wait_period":
            raw = (message.text or "").strip()
            try:
                start_s, end_s = raw.split()
                report = _generate_ref_csv(start_s, end_s)
            except ValueError as ve:
                return bot.reply_to(message, f"Ошибка: {ve}")
            except Exception as e:
                return bot.reply_to(message, f"Не удалось собрать отчёт: {e}")
            _admin_state.pop(uid, None)
            bot.send_document(message.chat.id, report)
            return


# --- Публичная функция для бота: получить активную скидку по коду
def get_active_discount_percent(code: str) -> Optional[int]:
    """
    Возвращает % скидки (1..100), если код существует, активен и не истёк.
    Иначе None.
    """
    if not code:
        return None
    code = code.strip().upper()
    _ensure_discounts_table()
    now = dt.datetime.utcnow().isoformat()
    with _db() as conn:
        cur = conn.execute(
            "SELECT percent, expires_at, active FROM discounts WHERE code=?",
            (code,)
        )
        row = cur.fetchone()
        if not row:
            return None
        percent, expires_at, active = row
        if active != 1:
            return None
        if expires_at and expires_at < now:
            return None
        try:
            return int(percent)
        except Exception:
            return None