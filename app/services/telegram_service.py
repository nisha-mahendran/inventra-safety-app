import httpx


class TelegramDeliveryError(RuntimeError):
    pass


async def send_alert(
    bot_token: str,
    chat_id: str,
    message: str,
    incident_id: str,
) -> None:
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "reply_markup": {
            "inline_keyboard": [
                [
                    {
                        "text": "I'm responding",
                        "callback_data": f"respond:{incident_id}",
                    }
                ]
            ]
        },
    }
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.post(url, json=payload)
            response.raise_for_status()
            result = response.json()
    except (httpx.HTTPError, ValueError) as error:
        raise TelegramDeliveryError("Telegram could not accept the alert") from error
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise TelegramDeliveryError("Telegram could not accept the alert")
