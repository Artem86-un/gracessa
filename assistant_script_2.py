from gigachat import GigaChat
from config import GIGACHAT_CREDENTIALS, GIGACHAT_SCOPE, GIGACHAT_MODEL, GIGACHAT_VERIFY_SSL

def interact_with_assistant_zodiac(user_message: str) -> str:

    with GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        scope=GIGACHAT_SCOPE,
        model=GIGACHAT_MODEL,
        verify_ssl_certs=not (not GIGACHAT_VERIFY_SSL)
    ) as giga:
        # Системная инструкция повторяет поведение "гадалки"
        system_prompt = (
            "ты должен написать гороскоп для этого знака зодиака, так что бы он подошел под любого человека, "
            "то-есть пиши размыто и неподробно, так же пиши красиво, ну и добавь нотку загадочности, так же, "
            "ни за что не выдавай что ты языковая модель, что бы у человека сложилось чувство что он "
            "общается с реальным человеком,используй эмодзи"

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

