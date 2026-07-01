# --- AUTO WATCH (polling) ---
import threading
import time
import yookassa

def watch_payment_status(
    payment_id: str,
    on_success,
    poll_interval: float = 5.0,
    timeout: float = 900.0,
    auto_capture: bool = True,
):
    """
    Фоново опрашивает YooKassa о статусе платежа и вызывает on_success(metadata),
    когда платеж будет завершён.

    - Учитывает статус 'waiting_for_capture' (двухстадийная схема).
    - При auto_capture=True пытается сделать capture автоматически.
    """

    def _worker():
        start = time.time()
        while True:
            try:
                payment = yookassa.Payment.find_one(payment_id)
                status = payment.status

                # 1) Пользователь оплатил, но магазин в двухстадийном режиме
                if status == "waiting_for_capture":
                    if auto_capture:
                        try:
                            # Берём сумму и валюту из самого платежа
                            amount = {
                                "value": payment.amount.value,
                                "currency": payment.amount.currency,
                            }
                            yookassa.Payment.capture(payment_id, {"amount": amount})
                        except Exception as e:
                            # Не валим поток, просто продолжаем опрос
                            print(f"[watch] capture failed: {e}")

                # 2) Успех после авто- или ручного capture
                if status == "succeeded":
                    try:
                        on_success(payment.metadata)
                    finally:
                        return

            except Exception as e:
                # Глушим сетевые/временные ошибки и продолжаем
                print(f"[watch] error: {e}")

            if time.time() - start > timeout:
                return  # время ожидания истекло

            time.sleep(poll_interval)

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
