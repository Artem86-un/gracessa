# -*- coding: utf-8 -*-
import sqlite3
import time
import requests
import telebot
from telebot import types
import yookassa
from yookassa import Payment
import uuid
from typing import Tuple
import threading
from types import SimpleNamespace
from typing import Optional, Tuple
import datab
from utils_payments import watch_payment_status  # автопроверка статусов
from assistant_script import interact_with_assistant
from assistant_script_2 import interact_with_assistant_zodiac
from assistant_script_3 import interact_with_assistant_taro
from assistant_script_4 import interact_with_assistant_karta
from assistant_script_5 import interact_with_assistant_rit
from config import ACCOUNT_ID, SECRET_KEY

# админ-меню и скидки
from admin_menu import init_admin, get_active_discount_percent

# REFERRAL: импорты реферальной системы
from referral_system import (
    init_referrals,                 # REFERRAL: init
    handle_start_ref, handle_new_user,      # REFERRAL: deep-link + закрепление
    ref_register_payment, ref_payment_succeeded,  # REFERRAL: учёт платежей
)

# === БАЗОВЫЕ ЦЕНЫ (руб) ===
PRICES = {
    'r_5': 249,
    'a_3': 199,
    'n_4': 299,
    't_2': 649,
    'l_6': 349,
    'c_7': 149,
    'd_8': 179,
}

bot = telebot.TeleBot('7117299629:AAGftYXAij5hCV0XQacG4NNJhTi_KK9G59Y')
SELECTING_ACTION = range(1)
previous_actions = {}
yookassa.Configuration.account_id = ACCOUNT_ID
yookassa.Configuration.secret_key = SECRET_KEY


# ===== УТИЛИТЫ UI / ВСПОМОГАТЕЛЬНЫЕ =====
def generate_main_menu():
    keyboard = types.ReplyKeyboardMarkup(row_width=2, resize_keyboard=True)
    buttons = [types.KeyboardButton(text=label) for label in
               ["Наши услуги✨", "Поддержка🆘", "Пользовательсое соглашение📜"]]
    keyboard.add(*buttons)
    return keyboard


def send_services_menu(chat_id: int):
    inline_keyboard = types.InlineKeyboardMarkup(row_width=2)
    buttons = [
        types.InlineKeyboardButton(text=label, callback_data=data)
        for label, data in [
            ("Гороскоп", "g_1"),
            ("Гадания на таро", "t_2"),
            ("Подбор амулета", "a_3"),
            ("Натальная карта", "n_4"),
            ("Помощь в проблеме", "r_5"),
            ("Расклад на любовь", "l_6"),
            ("Расклад на совместимость", "c_7"),
            ("Разбор сна", "d_8")
        ]
    ]
    inline_keyboard.add(*buttons)
    bot.send_message(chat_id, "Выбери категорию:", reply_markup=inline_keyboard)


def _dummy_call(chat_id: int, message_id=None):
    return SimpleNamespace(message=SimpleNamespace(chat=SimpleNamespace(id=chat_id), message_id=message_id))


def send_message(chat_id, text, reply_markup=None):
    bot.send_message(chat_id, text, reply_markup=reply_markup)


def safe_delete_callback_message(call, fallback_text: str = "✅ Обработано", delay_sec: float = 2.0):
    """
    Удаляет сообщение, на которое нажали inline-кнопкой (если возможно).
    Безопасно работает и с "псевдо-call" из _dummy_call(...).
    """
    msg_obj = getattr(call, "message", None)
    if msg_obj is None:
        return
    chat = getattr(msg_obj, "chat", None)
    chat_id = getattr(chat, "id", None) if chat else None
    msg_id = getattr(msg_obj, "message_id", None)
    if chat_id is None or msg_id is None:
        return
    try:
        bot.delete_message(chat_id, msg_id)
        return
    except Exception:
        pass
    try:
        bot.edit_message_reply_markup(chat_id, msg_id, reply_markup=None)
    except Exception:
        pass
    try:
        if getattr(msg_obj, "content_type", "") in ("photo", "video", "animation"):
            bot.edit_message_caption(chat_id, msg_id, caption=fallback_text, reply_markup=None)
        else:
            bot.edit_message_text(fallback_text, chat_id, msg_id, reply_markup=None)
    except Exception:
        return

    def _later_delete():
        try:
            bot.delete_message(chat_id, msg_id)
        except Exception:
            pass

    threading.Timer(delay_sec, _later_delete).start()


def safe_delete_message(chat_id: int, message_id: int, fallback_text: str = "✅ Обработано", delay_sec: float = 2.0):
    """Удаляет ОПРЕДЕЛЁННОЕ сообщение по id. Нужен для удаления карточки оплаты при автопроверке."""
    try:
        bot.delete_message(chat_id, message_id)
        return
    except Exception:
        pass
    try:
        bot.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
    except Exception:
        pass
    try:
        bot.edit_message_caption(chat_id, message_id, caption=fallback_text, reply_markup=None)
    except Exception:
        try:
            bot.edit_message_text(fallback_text, chat_id, message_id, reply_markup=None)
        except Exception:
            return

    def _later():
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass

    threading.Timer(delay_sec, _later).start()


def send_temporary_message(chat_id: int, text: str, delay: float = 5.0, **kwargs):
    """Отправляет сообщение и удаляет его через delay секунд."""
    msg = bot.send_message(chat_id, text, **kwargs)

    def _delete():
        try:
            bot.delete_message(chat_id, msg.message_id)
        except Exception:
            pass

    threading.Timer(delay, _delete).start()


def send_photo_with_text(chat_id: int, photo_path: str, text: str, header: str = "🔮 Ваш ответ:"):
    """
    Отправляет фото + текст. Если текст ≤1024 — кладёт в caption.
    Если длиннее — caption=header, а сам текст отдельным сообщением.
    """
    with open(photo_path, 'rb') as ph:
        if text and len(text) <= 1024:
            bot.send_photo(chat_id, ph, caption=text)
        else:
            bot.send_photo(chat_id, ph, caption=header)
    if text and len(text) > 1024:
        bot.send_message(chat_id, text)


def calc_discounted_amount(base_amount: int, code: Optional[str]) -> Tuple[int, int]:
    """
    Возвращает (final_amount, percent).
    Если кода нет/невалиден — (base_amount, 0).
    """
    if not code:
        return base_amount, 0
    try:
        percent = get_active_discount_percent(code)
    except Exception:
        percent = None
    if not percent:
        return base_amount, 0
    discounted = max(1, round(base_amount * (100 - percent) / 100))
    return discounted, int(percent)


# ===== ONBOARDING =====
@bot.message_handler(commands=['start'])
def send_welcome(message):
    handle_start_ref(message)  # REFERRAL: читаем ?start=ref_...

    datab.create_users_table()

    if not datab.user_exists(message.chat.id):
        markup = types.InlineKeyboardMarkup()
        sub_button = types.InlineKeyboardButton('Подписаться на канал', url='https://t.me/gracesa_channel')
        check_button = types.InlineKeyboardButton('Я подписался', callback_data='check_subscription')
        markup.add(sub_button, check_button)
        bot.send_message(message.chat.id, "Пожалуйста, подпишитесь на наш канал, чтобы продолжить использование бота.",
                         reply_markup=markup)
    else:
        markup = generate_main_menu()
        db = datab.Database('users.db')
        username = db.get_user_name(message.chat.id)
        bot.send_message(message.chat.id, f"Привет, {username}!\nРада тебя снова видеть😊💕", parse_mode='Markdown',
                         reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data == 'check_subscription')
def callback_check_subscription(call):
    chat_id = '@gracesa_channel'
    try:
        user_status = bot.get_chat_member(chat_id, call.from_user.id).status
        if user_status in ['member', 'administrator', 'creator']:
            if not datab.user_exists(call.from_user.id):
                datab.add_user(call.from_user.id, call.from_user.username, None)
                handle_new_user(call.from_user.id, call.from_user.username)  # REFERRAL: закрепить реферера
            bot.answer_callback_query(call.id, "Спасибо за подписку! Теперь вы можете использовать бота.")
            continue_interaction(call.message)
        else:
            bot.answer_callback_query(call.id, "Пожалуйста, подпишитесь на канал, чтобы начать использовать бота.",
                                      show_alert=True)
    except Exception as e:
        print(f"Ошибка при проверке статуса подписки: {e}")
        bot.answer_callback_query(call.id,
                                  "Произошла ошибка при проверке вашего статуса подписки. Попробуйте еще раз.",
                                  show_alert=True)


def continue_interaction(message):
    if datab.is_user_new(message.chat.id):
        bot.register_next_step_handler(message, get_name)
    else:
        main_menu_keyboard = generate_main_menu()
        markup = types.InlineKeyboardMarkup()
        menu_button = types.InlineKeyboardButton('Меню', callback_data='show_menu')
        markup.add(menu_button)
        user_id = message.chat.id
        db = datab.Database('users.db')
        username = db.get_user_name(user_id)
        with open(r'img/0de7bf35-482f-4aea-a586-e0cbeaa4e75a.png', 'rb') as photo:
            bot.send_photo(message.chat.id, photo,
                           caption="Привет👋\nЯ Грация, ваш проводник в мир тайных знаний и эзотерической мудрости✨🔮\nКак тебя зовут?")
        datab.add_user(message.chat.id, message.chat.username, None)
        handle_new_user(message.chat.id, message.from_user.username)  # REFERRAL: закрепить реферера
        bot.register_next_step_handler(message, get_name)


def get_name(message):
    name = message.text
    datab.update_user_name(message.chat.id, name)
    #bot.send_message(-1002038082933, f"Новый пользователь @{message.from_user.username}, id: {message.from_user.id}")
    markup = types.InlineKeyboardMarkup()
    menu_button = types.InlineKeyboardButton('Меню', callback_data='show_menu')
    markup.add(menu_button)
    bot.send_message(message.chat.id, f"Приятно познакомиться, {name}!", reply_markup=markup)


@bot.callback_query_handler(func=lambda call: call.data == 'show_menu')
def callback_show_menu(call):
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    main_menu_keyboard = generate_main_menu()
    send_message(call.message.chat.id, "Выбирай, друг мой💕", reply_markup=main_menu_keyboard)


# ===== СТАТИКА =====
@bot.message_handler(func=lambda message: message.text == 'Поддержка🆘')
def handle_support(message):
    markup = types.InlineKeyboardMarkup()
    btn_my_site = types.InlineKeyboardButton(text='Поддержка🆘', url='https://t.me/mega_liquidation')
    markup.add(btn_my_site)
    bot.send_message(message.chat.id, "Если у вас есть вопросы или пожелания — пишите, с радостью ответим😊💕",
                     reply_markup=markup)


@bot.message_handler(func=lambda message: message.text == 'Пользовательсое соглашение📜')
def handle_user_agreement(message):
    markup = types.InlineKeyboardMarkup()
    btn_my_site = types.InlineKeyboardButton(text='Пользовательсое соглашение📜',
                                             url='https://teletype.in/@gracesa/w7TZFSX9hvr')
    markup.add(btn_my_site)
    bot.send_message(message.chat.id, "Перед оплатой, пожалуйста, прочтите пользовательское соглашение",
                     reply_markup=markup)


# ===== ВОЗВРАТ В МЕНЮ УСЛУГ =====
@bot.callback_query_handler(func=lambda call: call.data == "back_to_main_menu")
def back_to_main_menu(call):
    safe_delete_callback_message(call)
    send_services_menu(call.message.chat.id)
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass


# ===== РАССЫЛКА (простая команда) =====
expected_user_id = 660862362

@bot.message_handler(commands=['rassilka'])
def handle_rassilka(message):
    if message.from_user.id == expected_user_id:
        bot.send_message(message.chat.id, "Введите текст для рассылки:")
        bot.register_next_step_handler(message, send_message_to_all)
    else:
        bot.send_message(message.chat.id, "У вас нет прав для выполнения этой команды.")


def send_message_to_all(message):
    conn = sqlite3.connect('users.db')
    cursor = conn.cursor()
    cursor.execute("SELECT DISTINCT user_id FROM users")
    user_ids = cursor.fetchall()
    conn.close()

    for user_id in user_ids:
        try:
            bot.send_message(user_id[0], message.text)
        except Exception as e:
            print(f"Ошибка при отправке сообщения пользователю с ID {user_id[0]}: {str(e)}")

    bot.send_message(message.chat.id, "Рассылка завершена.")


# ===== МЕНЮ УСЛУГ =====
@bot.message_handler(func=lambda message: message.text == 'Наши услуги✨')
def handle_categories(message):
    try:
        bot.delete_message(message.chat.id, message.message_id)
    except Exception:
        pass
    send_services_menu(message.chat.id)


# ===== ПОМОЩЬ В ПРОБЛЕМЕ (r_5) =====
@bot.callback_query_handler(func=lambda call: call.data == 'r_5')
def buy_handler(call):
    safe_delete_callback_message(call)
    base = PRICES['r_5']
    price = base
    payment_url, payment_id = create(price, call.message.chat.id)
    ref_register_payment(call.message.chat.id, payment_id, price)  # REFERRAL: pending

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_r5_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_r5_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

    with open(r'img/5a5e92df-b817-4ff5-b5d3-9c1e321b3975.png', 'rb') as photo_2:
        card_msg = bot.send_photo(
            call.message.chat.id, photo_2,
            "Помощь в проблеме — ваш путь к гармонии и пониманию скрытых сторон реальности. Стоимость: 150р.",
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL: success
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_r5_button_click(bot, _dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue r_5 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_r5_'))
def promo_r5_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или напишите - для отмены):")
    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler(_dummy_call(m.chat.id))
        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler(_dummy_call(m.chat.id))
        payment_url, payment_id = create(final, m.chat.id)
        ref_register_payment(m.chat.id, payment_id, final)  # REFERRAL: pending (promo)
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_r5_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
        with open(r'img/5a5e92df-b817-4ff5-b5d3-9c1e321b3975.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb)

        def _on_success(_):
            ref_payment_succeeded(payment_id)  # REFERRAL: success (promo)
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_r5_button_click(bot, _dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue r_5 (promo) error:", e)
        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create(amount, chat_id):
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},   # оставлено как есть
        'confirmation': {'type': 'redirect', 'return_url': 'p'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Помощь в проблеме'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_r5' in call.data)
def check_handler(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]  # REFERRAL
        ref_payment_succeeded(payment_id)      # REFERRAL
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_r5_button_click(bot, call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_r5_button_click(bot, call):
    mmsg = bot.send_message(call.message.chat.id, 'Пожалуйста, опишите ваш вопрос либо проблему как можно '
                                                  'конкретнее, я обязательно помогу тебе! ')
    bot.register_next_step_handler(mmsg, mmsg_handler)


def mmsg_handler(message):
    bot.send_message(message.chat.id, 'Уже работаю над вашим вопросом 👀')
    bot.send_chat_action(message.chat.id, 'typing')
    assistant_response = interact_with_assistant_rit(message.text)
    send_photo_with_text(message.chat.id, r'img/1718798c-8277-4832-9a8d-eaebc2da179f.png', assistant_response)


# ===== ПОДБОР АМУЛЕТА (a_3) =====
@bot.callback_query_handler(func=lambda call: call.data == 'a_3')
def buy_handler_2(call):
    safe_delete_callback_message(call)
    base = PRICES['a_3']
    price = base
    payment_url, payment_id = create_2(price, call.message.chat.id)
    ref_register_payment(call.message.chat.id, payment_id, price)  # REFERRAL

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_a3_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_a3_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
    with open(r'img/0a9628bb-37d7-4d73-9f4f-329f674dfac1.png', 'rb') as photo_4:
        card_msg = bot.send_photo(
            call.message.chat.id, photo_4,
            'Подбор амулета — уникальная услуга для тех, кто ищет талисман удачи, защиты и гармонии. Стоимость: 99р.',
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_a3_button_click(bot, _dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue a_3 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_a3_'))
def promo_a3_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")
    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_2(_dummy_call(m.chat.id))
        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_2(_dummy_call(m.chat.id))
        payment_url, payment_id = create_2(final, m.chat.id)
        ref_register_payment(m.chat.id, payment_id, final)  # REFERRAL
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_a3_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
        with open(r'img/0a9628bb-37d7-4d73-9f4f-329f674dfac1.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb)
        def _on_success(_):
            ref_payment_succeeded(payment_id)  # REFERRAL
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_a3_button_click(bot, _dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue a_3 (promo) error:", e)
        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_2(amount, chat_id):
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Подбор амулета'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_2(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_a3' in call.data)
def check_handler_2(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_2(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]  # REFERRAL
        ref_payment_succeeded(payment_id)      # REFERRAL
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_a3_button_click(bot, call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_a3_button_click(bot, call):
    def mmsg_handler_2(message):
        bot.send_message(message.chat.id, 'Так-так-так, смотрю что вам может подойти 👀🪬')
        bot.send_chat_action(message.chat.id, 'typing')
        assistant_response = interact_with_assistant(message.text)
        send_photo_with_text(message.chat.id, r'img/fe6599e2-9531-47be-932f-f63fb6736e24.png', assistant_response)

    mmsg = bot.send_message(call.message.chat.id, "Расскажи поподробнее, для каких целей тебе нужен амулет? "
                                                  "Я постараюсь подобрать что-то для тебя😊")
    bot.register_next_step_handler(mmsg, mmsg_handler_2)


# ===== НАТАЛЬНАЯ КАРТА (n_4) =====
@bot.callback_query_handler(func=lambda call: call.data == 'n_4')
def buy_handler_3(call):
    safe_delete_callback_message(call)
    base = PRICES['n_4']
    price = base
    payment_url, payment_id = create_3(price, call.message.chat.id)
    ref_register_payment(call.message.chat.id, payment_id, price)  # REFERRAL

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_n4_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_n4_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
    with open(r'img/3fd05483-6139-49eb-bf5e-beac662604a3.png', 'rb') as photo_6:
        card_msg = bot.send_photo(
            call.message.chat.id, photo_6,
            'Натальная карта — ваш уникальный космический отпечаток. Стоимость: 99р.',
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            req = bot.send_message(
                call.message.chat.id,
                'Введи пожалуйста следующие данные:\n'
                'Полное имя или инициалы.\n'
                'Дата рождения (дд.мм.гггг).\n'
                'Точное время рождения.\n'
                'Место рождения (город).',
                parse_mode='Markdown'
            )
            bot.register_next_step_handler(req, handle_karta_request)
        except Exception as e:
            print("Auto-continue n_4 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_n4_'))
def promo_n_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")
    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_3(_dummy_call(m.chat.id))
        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_3(_dummy_call(m.chat.id))
        payment_url, payment_id = create_3(final, m.chat.id)
        ref_register_payment(m.chat.id, payment_id, final)  # REFERRAL
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_n4_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
        with open(r'img/3fd05483-6139-49eb-bf5e-beac662604a3.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb)
        def _on_success(_):
            ref_payment_succeeded(payment_id)  # REFERRAL
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                req = bot.send_message(
                    m.chat.id,
                    'Введи, пожалуйста, данные:\n'
                    'Имя/инициалы\nДата рождения\nТочное время\nГород рождения.',
                    parse_mode='Markdown'
                )
                bot.register_next_step_handler(req, handle_karta_request)
            except Exception as e:
                print("Auto-continue n_4 (promo) error:", e)
        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_3(amount, chat_id):
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Натальная карта'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_3(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_n4' in call.data)
def check_handler_3(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_3(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]  # REFERRAL
        ref_payment_succeeded(payment_id)      # REFERRAL
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        otv = bot.send_message(call.message.chat.id,
                               'Введи пожалуйста следующие данные:\n'
                               'Полное имя или инициалы.\n'
                               'Дата рождения (дд.мм.гггг).\n'
                               'Точное время рождения.\n'
                               'Место рождения (город).',
                               parse_mode='Markdown')
        bot.register_next_step_handler(otv, handle_karta_request)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_karta_request(message):
    bot.send_message(message.chat.id, 'Все записала, вернусь с ответом! 😊✨')
    bot.send_chat_action(message.chat.id, 'typing')
    user_request = message.text
    question_karta = f"Натальная карта для человека, данные человека: {user_request}"
    assistant_response = interact_with_assistant_karta(question_karta)
    send_photo_with_text(message.chat.id, r'img/51be7820-e645-4168-a980-0faeec6c7652.png', assistant_response)


# ===== ТАРО (t_2) =====
tarot_deck_names = {
    '1': 'Таро Paйдepa-Уэйта',
    '2': 'Марсельское Таро',
    '3': 'Таро Папюса',
    '4': 'Таро Aлистepa Kpoули (Таро Тота)',
}

@bot.callback_query_handler(func=lambda call: call.data.startswith('pt_'))
def handle_tarot_deck(call):
    bot.send_chat_action(call.message.chat.id, 'typing')
    tarot_deck_type = call.data.split('_')[1]
    tarot_deck_name = tarot_deck_names.get(tarot_deck_type, 'неизвестная колода')
    bot.send_message(call.message.chat.id, f"Будет составлен расклад по колоде {tarot_deck_name}.\n"
                                           f"Напиши, пожалуйста, вопрос — чем подробнее, тем точнее ответ.")
    bot.register_next_step_handler(call.message, ask_assistant, tarot_deck_type)


def ask_assistant(message, tarot_deck_type):
    tarot_deck_name = tarot_deck_names.get(tarot_deck_type, 'неизвестная колода')
    user_request = message.text
    if user_request:
        bot.send_chat_action(message.chat.id, 'typing')
        question_taro = f"Гадание для человека на Таро, колода {tarot_deck_name}: вопрос к колоде {user_request}"
        bot.send_message(message.chat.id, 'Уже делаю расклад, минутку🎴')
        bot.send_chat_action(message.chat.id, 'typing')
        assistant_response = interact_with_assistant_taro(question_taro)
        send_photo_with_text(message.chat.id, r'img/bdc11637-f2ab-42f2-be93-0fdc685d56fa.png', assistant_response)


@bot.callback_query_handler(func=lambda call: call.data == 't_2')
def buy_handler_4(call):
    safe_delete_callback_message(call)
    base = PRICES['t_2']
    price = base
    payment_url, payment_id = create_4(price, call.message.chat.id)
    ref_register_payment(call.message.chat.id, payment_id, price)  # REFERRAL

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_t2_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_t2_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
    with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as photo_8:
        card_msg = bot.send_photo(
            call.message.chat.id, photo_8,
            '*Таро*\n\nЭто зеркало души и ключ к подсознанию; помогает принять важные решения. Стоимость: 250р.',
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_tarot_button(_dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue t_2 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_t2_'))
def promo_t2_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")
    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_4(_dummy_call(m.chat.id))
        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_4(_dummy_call(m.chat.id))
        payment_url, payment_id = create_4(final, m.chat.id)
        ref_register_payment(m.chat.id, payment_id, final)  # REFERRAL
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_t2_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))
        with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb, parse_mode='Markdown')
        def _on_success(_):
            ref_payment_succeeded(payment_id)  # REFERRAL
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_tarot_button(_dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue t_2 (promo) error:", e)
        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_4(amount, chat_id):
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Таро'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_4(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_t2' in call.data)
def check_handler_4(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_4(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]  # REFERRAL
        ref_payment_succeeded(payment_id)      # REFERRAL
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_tarot_button(call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_tarot_button(call):
    inline_keyboard = types.InlineKeyboardMarkup(row_width=1)
    buttons = [
        types.InlineKeyboardButton(text='Таро Paйдepa-Уэйта', callback_data='pt_1'),
        types.InlineKeyboardButton(text='Марсельское Таро', callback_data='pt_2'),
        types.InlineKeyboardButton(text='Таро Папюса', callback_data='pt_3'),
        types.InlineKeyboardButton(text='Таро Aлиcтepa Kpoули (Таро Тота)', callback_data='pt_4'),
        types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu')
    ]
    inline_keyboard.add(*buttons)
    bot.send_message(call.message.chat.id, "Выберите колоду Таро:", reply_markup=inline_keyboard)


# ===== ГОРОСКОП (g_1, pg_#) =====
@bot.callback_query_handler(func=lambda call: call.data.startswith('g_1'))
def handle_zodiac_button(call):
    safe_delete_callback_message(call)
    send_zodiac_sign_buttons(bot, call.message.chat.id)


@bot.callback_query_handler(func=lambda call: call.data.startswith('pg_'))
def handle_zodiac_sign(call):
    safe_delete_callback_message(call)

    bot.send_chat_action(call.message.chat.id, 'typing')
    zodiac_number = int(call.data.split('_')[1])
    zodiac_signs = ["Овен", "Телец", "Близнецы", "Рак", "Лев", "Дева", "Весы",
                    "Скорпион", "Стрелец", "Козерог", "Водолей", "Рыбы"]

    zodiac_sign = zodiac_signs[zodiac_number - 1]
    user_id = call.message.chat.id
    db = datab.Database('users.db')
    username = db.get_user_name(user_id)
    question = f"Гороскоп на день для человека с именем {username} и знаком зодиака {zodiac_sign}:"
    bot.send_message(call.message.chat.id, 'Минутку, смотрю на звезды👀✨')
    bot.send_chat_action(call.message.chat.id, 'typing')
    assistant_response = interact_with_assistant_zodiac(question)
    send_photo_with_text(call.message.chat.id, r'img/d7406adf-e51b-4bf9-9002-54d4d9441cbe.png', assistant_response)


def send_zodiac_sign_buttons(bot, chat_id):
    inline_keyboard = types.InlineKeyboardMarkup(row_width=3)
    buttons = [
        types.InlineKeyboardButton(text=f'Овен♈', callback_data='pg_1'),
        types.InlineKeyboardButton(text=f'Телец♉', callback_data='pg_2'),
        types.InlineKeyboardButton(text=f'Близнецы♊', callback_data='pg_3'),
        types.InlineKeyboardButton(text=f'Рак♋', callback_data='pg_4'),
        types.InlineKeyboardButton(text=f'Лев♌', callback_data='pg_5'),
        types.InlineKeyboardButton(text=f'Дева♍', callback_data='pg_6'),
        types.InlineKeyboardButton(text=f'Весы♎', callback_data='pg_7'),
        types.InlineKeyboardButton(text=f'Скорпион♏', callback_data='pg_8'),
        types.InlineKeyboardButton(text=f'Стрелец♐', callback_data='pg_9'),
        types.InlineKeyboardButton(text=f'Козерог♑', callback_data='pg_10'),
        types.InlineKeyboardButton(text=f'Водолей♒', callback_data='pg_11'),
        types.InlineKeyboardButton(text=f'Рыбы♓', callback_data='pg_12'),
        types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu')
    ]
    inline_keyboard.add(*buttons)
    with open(r'img/63a595c1-97fd-4072-9ea7-638169b273b7.png', 'rb') as photo_10:
        bot.send_photo(chat_id, photo_10, caption="Выберите ваш знак зодиака:", reply_markup=inline_keyboard)

# ===== РАСКЛАД НА ЛЮБОВЬ (l_6) =====
@bot.callback_query_handler(func=lambda call: call.data == 'l_6')
def buy_handler_love(call):
    safe_delete_callback_message(call)
    base = PRICES['l_6']
    price = base

    payment_url, payment_id = create_5(price, call.message.chat.id)          # LOVE
    ref_register_payment(call.message.chat.id, payment_id, price)            # REFERRAL + LOVE

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_l6_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_l6_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

    # можно использовать уже имеющуюся tarot-картинку
    with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as photo:
        card_msg = bot.send_photo(
            call.message.chat.id, photo,
            '*Расклад на любовь*\n\nГлубокий анализ отношений, чувств и перспектив. Стоимость: {0}₽.'.format(price),
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL + LOVE
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_love_after_pay(_dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue l_6 error:", e)

    # авто-проверка статуса
    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_l6_'))
def promo_love_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")

    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_love(_dummy_call(m.chat.id))

        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_love(_dummy_call(m.chat.id))

        payment_url, payment_id = create_5(final, m.chat.id)             # LOVE
        ref_register_payment(m.chat.id, payment_id, final)               # REFERRAL + LOVE

        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_l6_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

        with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb, parse_mode='Markdown')

        def _on_success(_):
            ref_payment_succeeded(payment_id)                             # REFERRAL + LOVE
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_love_after_pay(_dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue l_6 (promo) error:", e)

        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_5(amount, chat_id):
    # LOVE: YooKassa create
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Расклад на любовь'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_5(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_l6' in call.data)
def check_handler_5(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_5(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]
        ref_payment_succeeded(payment_id)  # REFERRAL + LOVE
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_love_after_pay(call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_love_after_pay(call):
    """
    После успешной оплаты — спрашиваем ввод и генерируем расклад.
    """
    ask = bot.send_message(call.message.chat.id,
                           "Опиши, пожалуйста, ситуацию: вы вместе/нет, как давно, какие вопросы волнуют. "
                           "Чем конкретнее, тем точнее расклад ❤️")
    bot.register_next_step_handler(ask, love_reading_ask)


def love_reading_ask(message):
    bot.send_message(message.chat.id, 'Готовлю любовный расклад… минутку 💞')
    bot.send_chat_action(message.chat.id, 'typing')

    # Можно использовать общий движок Таро: формируем «любовный» промпт
    user_request = (message.text or "").strip()
    question = (
        "Сделай детальный любовный расклад Таро (с фокусом на чувства, намерения, перспективы, "
        "совет и возможные риски). Отвечай структурно: 1) Чувства, 2) Намерения, 3) Ближайшее развитие, "
        "4) Препятствия/риски, 5) Совет. Ситуация пользователя: " + user_request
    )

    # Если хочешь, можно сделать отдельную функцию в assistant_script_3 (например, interact_with_assistant_love)
    assistant_response = interact_with_assistant_taro(question)

    # Отправляем красиво: если текст длинный, уйдёт частью в сообщение
    send_photo_with_text(message.chat.id, r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', assistant_response)

# ===== РАСКЛАД НА СОВМЕСТИМОСТЬ (c_7) =====
@bot.callback_query_handler(func=lambda call: call.data == 'c_7')
def buy_handler_compat(call):
    safe_delete_callback_message(call)
    base = PRICES['c_7']
    price = base

    payment_url, payment_id = create_6(price, call.message.chat.id)                 # COMPAT
    ref_register_payment(call.message.chat.id, payment_id, price)                   # REFERRAL + COMPAT

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_c7_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_c7_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

    with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as photo:
        card_msg = bot.send_photo(
            call.message.chat.id, photo,
            '*Расклад на совместимость*\n\nГлубокий разбор совместимости пары: чувства, динамика, точки роста, перспективы. Стоимость: {0}₽.'.format(price),
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)  # REFERRAL + COMPAT
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_compat_after_pay(_dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue c_7 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_c7_'))
def promo_compat_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")

    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_compat(_dummy_call(m.chat.id))

        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_compat(_dummy_call(m.chat.id))

        payment_url, payment_id = create_6(final, m.chat.id)               # COMPAT
        ref_register_payment(m.chat.id, payment_id, final)                 # REFERRAL + COMPAT

        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_c7_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

        with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb, parse_mode='Markdown')

        def _on_success(_):
            ref_payment_succeeded(payment_id)                               # REFERRAL + COMPAT
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_compat_after_pay(_dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue c_7 (promo) error:", e)

        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_6(amount, chat_id):
    # COMPAT: YooKassa create
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Расклад на совместимость'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_6(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_c7' in call.data)
def check_handler_6(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_6(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]
        ref_payment_succeeded(payment_id)  # REFERRAL + COMPAT
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_compat_after_pay(call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_compat_after_pay(call):
    """
    После успешной оплаты — спрашиваем ввод и генерируем расклад.
    """
    ask = bot.send_message(
        call.message.chat.id,
        "Укажи данные двух людей (имена, при желании даты/знаки):\n"
        "— как давно знакомы/в отношениях\n— что беспокоит\n— чего хочешь от расклада 💑"
    )
    bot.register_next_step_handler(ask, compat_reading_ask)


def compat_reading_ask(message):
    bot.send_message(message.chat.id, 'Готовлю расклад на совместимость… минутку 💞')
    bot.send_chat_action(message.chat.id, 'typing')

    user_request = (message.text or "").strip()
    question = (
        "Сделай детальный расклад Таро на совместимость пары. Отвечай структурно:\n"
        "1) Текущая динамика и роли\n2) Чувства и намерения обеих сторон\n"
        "3) Сильные и слабые стороны союза\n4) Потенциал и риски в ближайшие 1–3 месяца\n"
        "5) Совет по действиям (что усилить/чего избегать)\n"
        "Контекст пользователя: " + user_request
    )

    assistant_response = interact_with_assistant_taro(question)
    send_photo_with_text(message.chat.id, r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', assistant_response)

# ===== РАЗБОР СНА (d_8) =====
@bot.callback_query_handler(func=lambda call: call.data == 'd_8')
def buy_handler_dream(call):
    safe_delete_callback_message(call)
    base = PRICES['d_8']
    price = base

    payment_url, payment_id = create_7(price, call.message.chat.id)          # DREAM
    ref_register_payment(call.message.chat.id, payment_id, price)            # REFERRAL

    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton(text=f'Оплатить ({price}₽)', url=payment_url))
    markup.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_d8_{payment_id}'))
    markup.add(types.InlineKeyboardButton(text='🎟 Ввести промокод', callback_data=f'promo_d8_{base}'))
    markup.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

    with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as photo:  # можешь заменить на любую подходящую картинку
        card_msg = bot.send_photo(
            call.message.chat.id, photo,
            '*Разбор сна 💤*\n\nРасшифровка символов, смысл сна, послание подсознания и предсказательный аспект. Стоимость: {0}₽.'.format(price),
            reply_markup=markup, parse_mode='Markdown'
        )

    def _on_success(_metadata):
        ref_payment_succeeded(payment_id)
        try:
            safe_delete_message(call.message.chat.id, card_msg.message_id)
            send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
            handle_dream_after_pay(_dummy_call(call.message.chat.id))
        except Exception as e:
            print("Auto-continue d_8 error:", e)

    watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)


@bot.callback_query_handler(func=lambda call: call.data.startswith('promo_d8_'))
def promo_dream_ask(call):
    safe_delete_callback_message(call)
    base_amount = int(call.data.split('_')[-1])

    msg = bot.send_message(call.message.chat.id, "Введите промокод (или - для отмены):")

    def _got_code(m):
        code = (m.text or "").strip()
        if code == "-":
            return buy_handler_dream(_dummy_call(m.chat.id))

        final, percent = calc_discounted_amount(base_amount, code)
        if percent == 0:
            bot.send_message(m.chat.id, "Промокод не найден, выключен или истёк.")
            return buy_handler_dream(_dummy_call(m.chat.id))

        payment_url, payment_id = create_7(final, m.chat.id)
        ref_register_payment(m.chat.id, payment_id, final)

        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton(text=f'Оплатить ({final}₽, -{percent}%)', url=payment_url))
        kb.add(types.InlineKeyboardButton(text='Проверить оплату', callback_data=f'check_d8_{payment_id}'))
        kb.add(types.InlineKeyboardButton(text='Назад', callback_data='back_to_main_menu'))

        with open(r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', 'rb') as ph:
            bot.send_photo(m.chat.id, ph, f"Скидка применена: -{percent}%\nИтоговая цена: {final}₽", reply_markup=kb, parse_mode='Markdown')

        def _on_success(_):
            ref_payment_succeeded(payment_id)
            try:
                send_temporary_message(m.chat.id, 'Оплата успешно прошла! 😊', delay=5)
                handle_dream_after_pay(_dummy_call(m.chat.id))
            except Exception as e:
                print("Auto-continue d_8 (promo) error:", e)

        watch_payment_status(payment_id, _on_success, poll_interval=5.0, timeout=900.0, auto_capture=True)

    bot.register_next_step_handler(msg, _got_code)


def create_7(amount, chat_id):
    # DREAM: YooKassa create
    id_key = str(uuid.uuid4())
    payment = Payment.create({
        "amount": {'value': amount, 'currency': "RUB"},
        'paymnet_method_data': {'type': 'bank_card'},
        'confirmation': {'type': 'redirect', 'return_url': 'https://t.me/Gracesa_bot'},
        'capture': True,
        'metadata': {'chat_id': chat_id},
        'description': 'Разбор сна'
    }, id_key)
    return payment.confirmation.confirmation_url, payment.id


def check_7(payment_id):
    payment = yookassa.Payment.find_one(payment_id)
    return payment.metadata if payment.status == 'succeeded' else False


@bot.callback_query_handler(func=lambda call: 'check_d8' in call.data)
def check_handler_7(call):
    bot.answer_callback_query(call.id, "Проверяем оплату…")
    result = check_7(call.data.split('_')[-1])
    if result:
        payment_id = call.data.split('_')[-1]
        ref_payment_succeeded(payment_id)
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        send_temporary_message(call.message.chat.id, 'Оплата успешно прошла! 😊', delay=5)
        handle_dream_after_pay(call)
    else:
        msg = bot.send_message(call.message.chat.id, 'Оплата еще не прошла или возникла ошибка🤕\n'
                                                     'Попробуйте повторить через пару минут, '
                                                     'если увидите это сообщение снова, обратитесь в поддержку.',
                               parse_mode='Markdown')
        time.sleep(5)
        bot.delete_message(chat_id=call.message.chat.id, message_id=msg.message_id)


def handle_dream_after_pay(call):
    """После успешной оплаты — спрашиваем сон."""
    ask = bot.send_message(
        call.message.chat.id,
        "Опиши, пожалуйста, свой сон 💤\n\n"
        "— Что происходило?\n— Кто был во сне?\n— Какие эмоции испытывал?\n\n"
        "Чем подробнее опишешь — тем точнее получится разбор."
    )
    bot.register_next_step_handler(ask, dream_reading_ask)


def dream_reading_ask(message):
    bot.send_message(message.chat.id, 'Анализирую сон... 🔮 минутку...')
    bot.send_chat_action(message.chat.id, 'typing')

    dream_text = (message.text or "").strip()
    prompt = (
        "Разбери сон подробно. Объясни символику, психологический и духовный смысл, "
        "а также предсказательный аспект, если он прослеживается. "
        "В конце дай краткий совет от Таро, как интерпретировать это послание. "
        "Сон: " + dream_text
    )

    assistant_response = interact_with_assistant_taro(prompt)
    send_photo_with_text(message.chat.id, r'img/ebf18778-a6a5-4c93-8e21-1fbdbc686111.png', assistant_response)

# ===== ИНИЦИАЛИЗАЦИЯ АДМИН-МЕНЮ =====
init_admin(bot)

# ===== ИНИЦИАЛИЗАЦИЯ РЕФЕРАЛОК =====
REF_STATS_CHANNEL = -1002038082933  # REFERRAL: канал уведомлений
init_referrals(bot, channel_id=REF_STATS_CHANNEL, bot_username="Gracesa_bot")  # REFERRAL


# ===== RUN =====
try:
    bot.polling()
except Exception as e:
    print(e)
