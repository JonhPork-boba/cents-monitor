"""Узнать chat_id для Telegram-бота.

1) Создай бота у @BotFather, получи токен.
2) Напиши своему боту в Telegram любое сообщение (например «привет»).
   Если хочешь уведомления в группу — добавь бота в группу и напиши там что-нибудь.
3) Запусти:  python3 get_chat_id.py   и вставь токен, когда спросит (ввод не отображается).
Скрипт покажет chat_id всех чатов, откуда бот получал сообщения. Токен никуда не сохраняется.
"""
import getpass
import json
import urllib.request

token = getpass.getpass("Токен бота (ввод скрыт): ").strip()
try:
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getUpdates", timeout=20) as r:
        data = json.loads(r.read().decode())
except Exception as e:  # текст ошибки не печатаем: в нём может быть URL с токеном
    raise SystemExit(f"Не удалось связаться с Telegram ({type(e).__name__}) — проверь токен и интернет.")
if not data.get("ok"):
    raise SystemExit("Telegram ответил ошибкой — проверь токен.")
seen = {}
for u in data.get("result", []):
    msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
    chat = msg.get("chat")
    if chat:
        seen[chat["id"]] = chat.get("title") or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")])) or chat.get("username")
if not seen:
    print("Сообщений нет. Напиши боту что-нибудь в Telegram и запусти ещё раз.")
for cid, name in seen.items():
    print(f"chat_id = {cid}   ({name})")
