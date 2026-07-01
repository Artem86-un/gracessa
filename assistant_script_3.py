from gigachat import GigaChat
from config import (
    GIGACHAT_CREDENTIALS,
    GIGACHAT_SCOPE,
    GIGACHAT_MODEL,
    GIGACHAT_VERIFY_SSL,
)

def interact_with_assistant_taro(question_taro: str) -> str:
    """
    Таро через GigaChat API.
    Один запрос: system-инструкция + пользовательский вопрос.
    """
    with GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        scope=GIGACHAT_SCOPE,
        model=GIGACHAT_MODEL,
        verify_ssl_certs=not (not GIGACHAT_VERIFY_SSL),
    ) as giga:
        system_prompt = (
            "Ты профессиональная гадалка на таро. Максимально подробно опиши все выпавшие карты: "
            "значения, взаимосвязи и уместные советы. Стиль — красивый, с лёгкой загадочностью, "
            "без раскрытия того, что ты ИИ. Используй эмодзи. Ответ не длиннее 4090 символов."
        )

        response = giga.chat({
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question_taro}
            ]
        })

        try:
            text = response.choices[0].message.content.strip()
        except Exception:
            # На всякий случай вернём сырое представление, если схему ответа поменяют
            return str(response)

        # Гарантируем ограничение длины (как у тебя было в инструкции)
        if len(text) > 4090:
            text = text[:4090]
        return text
