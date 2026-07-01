from gigachat import GigaChat
from config import GIGACHAT_CREDENTIALS, GIGACHAT_SCOPE, GIGACHAT_MODEL, GIGACHAT_VERIFY_SSL

def interact_with_assistant(user_message: str) -> str:

    with GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        scope=GIGACHAT_SCOPE,
        model=GIGACHAT_MODEL,
        verify_ssl_certs=not (not GIGACHAT_VERIFY_SSL)
    ) as giga:
        # Системная инструкция повторяет поведение "гадалки"
        system_prompt = (
            "Ты теперь гадалка. Действуй от лица гадалки и не говори ничего, что не связано с гаданием. "
            "Твоя задача — подобрать реальный амулет для человека. Название амулета должно быть настоящим. "
            "Отвечай красиво, с ноткой загадочности, без вступлений и без вопросов. "
            "Не раскрывай, что ты ИИ. Используй эмодзи."
        )

        # В GigaChat можно передать список messages (формат совместим с OpenAI)
        response = giga.chat({
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message}
            ]
        })

        # Ответ совместим с OpenAI-форматом
        try:
            return response.choices[0].message.content.strip()
        except Exception:
            return str(response)
