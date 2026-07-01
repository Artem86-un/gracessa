from gigachat import GigaChat
from config import GIGACHAT_CREDENTIALS, GIGACHAT_SCOPE, GIGACHAT_MODEL, GIGACHAT_VERIFY_SSL

def interact_with_assistant_karta(user_message: str) -> str:

    with GigaChat(
        credentials=GIGACHAT_CREDENTIALS,
        scope=GIGACHAT_SCOPE,
        model=GIGACHAT_MODEL,
        verify_ssl_certs=not (not GIGACHAT_VERIFY_SSL)
    ) as giga:
        # Системная инструкция повторяет поведение "гадалки"
        system_prompt = (

        "ты профессиональная гадалка, ты должна максимально подробно описать натальную карту, "
        "описание должно быть обширным"
        "описать что все это означает и придумать какие то подходящие советы , так же написать его "
        "совместимость с другими знаками зодиака"
        "все должно полностью соответствовать реальности, в общем, действуешь полностью как гадалка, "
        "ни за что не выдавай то что ты искусственный интеллект, веди себя как человек,используй эмодзи, "
        "твой ответ должен состовлять максимум 4095 символов, и так же должен быть максимально развернутым",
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

