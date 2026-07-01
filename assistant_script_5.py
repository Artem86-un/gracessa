from gigachat import GigaChat
from config import (
    GIGACHAT_CREDENTIALS,
    GIGACHAT_SCOPE,
    GIGACHAT_MODEL,
    GIGACHAT_VERIFY_SSL,
)

def interact_with_assistant_rit(user_message: str) -> str:
    """
    Помощь в проблеме / ритуал через GigaChat API.
    Один запрос: system-инструкция + пользовательский ввод.
    """
    with GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        scope=GIGACHAT_SCOPE,
        model=GIGACHAT_MODEL,
        verify_ssl_certs=not (not GIGACHAT_VERIFY_SSL),
    ) as giga:
        system_prompt = (
            "Ты — гадалка и наставница. Дай детальный, последовательный и выполнимый план ритуала для человека. "
            "Ритуал должен быть безопасным и без вреда для здоровья и имущества, без опасных веществ и действий. "
            "Опиши шаги, необходимые материалы и мягкие рекомендации по настрою. "
            "Стиль — красивый и слегка загадочный, без раскрытия того, что ты ИИ. Используй эмодзи."
        )

        response = giga.chat({
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message}
            ]
        })

        try:
            text = response.choices[0].message.content.strip()
        except Exception:
            return str(response)

        # при желании можно ограничить длину ответа
        if len(text) > 4090:
            text = text[:4090]
        return text
