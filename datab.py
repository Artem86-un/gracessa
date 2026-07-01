import sqlite3

DB_NAME = 'users.db'

def create_connection(db_name=DB_NAME, timeout=30):
    # check_same_thread=False — т.к. PyTelegramBotAPI многопоточен
    conn = sqlite3.connect(db_name, timeout=timeout, check_same_thread=False)
    # Базовые PRAGMA для уменьшения конфликтов блокировок
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")  # ждать до 30 секунд, если база занята
    return conn

def create_users_table():
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute('''CREATE TABLE IF NOT EXISTS users
                          (id INTEGER PRIMARY KEY,
                           user_id INTEGER UNIQUE,
                           username TEXT,
                           name TEXT,
                           is_subscribed BOOLEAN DEFAULT 0)''')
        conn.commit()

def modify_users_table():
    # оставляем для обратной совместимости
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(users)")
        columns = [info[1] for info in cursor.fetchall()]
        if 'is_subscribed' not in columns:
            cursor.execute('ALTER TABLE users ADD COLUMN is_subscribed BOOLEAN DEFAULT 0')
            conn.commit()

def add_user(user_id, username, name):
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR IGNORE INTO users (user_id, username, name) VALUES (?, ?, ?)",
            (user_id, username, name)
        )
        conn.commit()

def user_exists(user_id):
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM users WHERE user_id=?", (user_id,))
        return cursor.fetchone() is not None

def is_user_new(user_id):
    # твой исходный смысл — пользователя ещё нет в БД?
    return not user_exists(user_id)

def update_user_name(user_id, name):
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET name=? WHERE user_id=?", (name, user_id))
        conn.commit()

def update_subscription_status(user_id, subscription_status):
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET is_subscribed=? WHERE user_id=?", (subscription_status, user_id))
        conn.commit()

def get_user_name(user_id):
    with create_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT name FROM users WHERE user_id=?", (user_id,))
        row = cursor.fetchone()
        return row[0] if row else None

# Совместимость с твоим текущим использованием datab.Database('users.db')
class Database:
    def __init__(self, db_name=DB_NAME):
        self.db_name = db_name
    def get_user_name(self, user_id):
        with create_connection(self.db_name) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM users WHERE user_id=?", (user_id,))
            row = cursor.fetchone()
            return row[0] if row else None

def main():
    create_users_table()
    modify_users_table()

if __name__ == "__main__":
    main()
