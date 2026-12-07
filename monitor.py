"""Облачный монитор CEnT-S (CISIA) с уведомлениями в Telegram.

Запускается по расписанию в GitHub Actions (см. .github/workflows/cents.yml) или вручную.
Смотрит две страницы CISIA:
  BOOK — сессии, на которые открыта запись (со статусом мест);
  PLAN — все запланированные даты на год (date=tutte): новые даты появляются тут раньше записи.

Пишет в Telegram, если:
  * в PLAN появилась новая будущая дата/сессия;
  * в BOOK открылась запись на новую сессию;
  * в BOOK у сессии появились свободные места (статус не «POSTI ESAURITI») и регистрация не закрыта;
  * раз в день — короткий отчёт «работаю» (HEARTBEAT_HOUR_UTC);
  * если сайт не открывается 3 запуска подряд — предупреждение (один раз).

Настройки через переменные окружения:
  TELEGRAM_BOT_TOKEN   — токен бота (секрет GitHub)
  TELEGRAM_CHAT_ID     — куда слать (секрет GitHub); можно несколько через запятую
  ONLY_CASA=1          — сообщать только о сессиях «из дома» (CENT@CASA)
  HEARTBEAT_HOUR_UTC   — час (UTC) ежедневного отчёта, по умолчанию 6; пусто — без отчёта
Без токена работает в «сухом» режиме: печатает сообщения в консоль.
Только стандартная библиотека Python 3.9+.
"""
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, date, timezone

URL_BOOK = "https://testcisia.it/calendario.php?tolc=cents&lingua=inglese"
URL_LOGIN = "https://testcisia.it/studenti_tolc/login_sso.php"  # вход в кабинет для брони
URL_PLAN = "https://testcisia.it/calendario.php?tolc=cents&lingua=inglese&date=tutte"
HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.environ.get("STATE_FILE", os.path.join(HERE, "state.json"))
SOLD_OUT = "POSTI ESAURITI"

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_IDS = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]
ONLY_CASA = os.environ.get("ONLY_CASA", "") == "1"
_hb = os.environ.get("HEARTBEAT_HOUR_UTC", "6").strip()
HEARTBEAT_HOUR_UTC = int(_hb) if _hb.isdigit() else None


# ---------------------------------------------------------------- Telegram
def send(text):
    """Отправить сообщение во все чаты. Без токена — печать в консоль (сухой режим)."""
    if not TOKEN or not CHAT_IDS:
        print("[DRY-RUN telegram]\n" + text)
        return True
    ok = True
    for n, chat in enumerate(CHAT_IDS, 1):
        data = urllib.parse.urlencode({"chat_id": chat, "text": text,
                                       "disable_web_page_preview": "true"}).encode()
        try:
            req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data)
            with urllib.request.urlopen(req, timeout=20) as r:
                ok = ok and json.loads(r.read().decode()).get("ok", False)
        except Exception as e:  # ни токен, ни chat_id в лог не попадают
            print(f"telegram error for recipient #{n}: {type(e).__name__}")
            ok = False
    return ok


# ---------------------------------------------------------------- CISIA
def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (cents-monitor)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="ignore")


def _cells(page):
    for tr in re.findall(r"<tr.*?</tr>", page, flags=re.S):
        yield [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
               for c in re.findall(r"<td.*?</td>", tr, flags=re.S)]


def _d(s):
    try:
        return datetime.strptime(s, "%d/%m/%Y").date()
    except (ValueError, TypeError):
        return None


def parse_book(page):
    """8 столбцов: формат, вуз, регион, город, конец регистрации, места, статус, дата теста."""
    out = []
    for c in _cells(page):
        if len(c) >= 8 and _d(c[7]):
            mode, uni, _region, city, reg_end, seats, status, test_date = c[:8]
            out.append({"mode": mode, "uni": uni, "city": city, "reg_end": reg_end,
                        "seats": seats, "status": status, "date": test_date})
    return out


def parse_plan(page):
    """5 столбцов: вуз, регион, город, формат, дата теста."""
    out = []
    for c in _cells(page):
        if len(c) == 5 and _d(c[4]):
            uni, _region, city, mode, test_date = c
            out.append({"mode": mode, "uni": uni, "city": city, "date": test_date})
    return out


def key(r):
    return f"{r['date']}|{r['mode']}|{r['uni']}"


def is_future(r):
    d = _d(r["date"])
    return d is not None and d >= date.today()


def reg_open(r):
    d = _d(r.get("reg_end"))
    return d is None or d >= date.today()


def wanted(r):
    return not ONLY_CASA or "CASA" in r["mode"].upper()


def line(r, with_reg=False):
    s = f"• {r['date']} — {r['mode']} — {r['uni'][:60]} ({r['city']})"
    if with_reg:
        s += f", запись до {r['reg_end']} 14:00 CET"
    return s


# ---------------------------------------------------------------- main
def main():
    state = {}
    if os.path.exists(STATE):
        with open(STATE, encoding="utf-8") as f:
            state = json.load(f)
    old_book, old_plan = state.get("book", {}), state.get("plan", {})
    first_run = not old_book and not old_plan
    now = datetime.now(timezone.utc)

    try:
        book = parse_book(fetch(URL_BOOK))
        plan = parse_plan(fetch(URL_PLAN))
        if not book and not plan:
            raise ValueError("обе таблицы пустые — изменилась вёрстка?")
    except Exception as e:
        fails = state.get("fails", 0) + 1
        state["fails"] = fails
        print(f"ошибка загрузки ({fails} подряд): {e}")
        if fails == 3:
            send("⚠️ Монитор CEnT-S: сайт CISIA не открывается 3 проверки подряд "
                 f"({type(e).__name__}). Проверь вручную:\n{URL_BOOK}")
        _save(state)
        return 0

    new_plan, opened, freed = [], [], []
    for r in plan:
        if is_future(r) and wanted(r) and not first_run and key(r) not in old_plan:
            new_plan.append(r)
    for r in book:
        if not wanted(r):
            continue
        k = key(r)
        free = SOLD_OUT not in r["status"].upper() and reg_open(r)
        was_sold = SOLD_OUT in old_book.get(k, {}).get("status", "").upper()
        if not first_run and k not in old_book:
            opened.append(r)
        elif free and (first_run or was_sold):
            freed.append(r)

    msgs = []
    if freed:
        msgs.append("🟢 CEnT-S: ЕСТЬ СВОБОДНЫЕ МЕСТА — бронируй в CISIA Student Area!\n"
                    + "\n".join(line(r, True) + f" — места: {r['seats']}" for r in freed))
    if opened:
        msgs.append("🔔 CEnT-S: открылась запись на новые сессии\n"
                    + "\n".join(line(r, True) + f" — {r['status'] or r['seats']}" for r in opened))
    if new_plan:
        msgs.append("📅 CEnT-S: в календаре появились новые даты (запись может открыться позже)\n"
                    + "\n".join(line(r) for r in sorted(new_plan, key=lambda r: _d(r["date"]))))
    if msgs:
        send("\n\n".join(msgs) + f"\n\n👉 Бронь: {URL_LOGIN}\nКалендарь: {URL_BOOK}\nВсе даты: {URL_PLAN}")

    if first_run:
        send("✅ Монитор CEnT-S запущен. Сейчас: "
             f"в записи {len(book)} сессий (свободных {sum(1 for r in book if SOLD_OUT not in r['status'].upper())}), "
             f"будущих дат в календаре {sum(1 for r in plan if is_future(r))}. "
             "Напишу, когда появятся новые даты или места.")

    today = now.date().isoformat()
    if (HEARTBEAT_HOUR_UTC is not None and not first_run and not msgs
            and state.get("heartbeat") != today and now.hour >= HEARTBEAT_HOUR_UTC):
        fut = sorted({r["date"] for r in plan if is_future(r)}, key=_d)
        send("🟡 Монитор CEnT-S работает, новых дат и мест нет. "
             f"Будущие даты в календаре: {', '.join(fut) if fut else 'нет'}.")
        state["heartbeat"] = today
    elif msgs:
        state["heartbeat"] = today   # сегодня уже писали — отдельный отчёт не нужен

    if state.get("fails", 0) >= 3:
        send("✅ Монитор CEnT-S: сайт CISIA снова открывается.")
    # дата (не время) последней успешной проверки: state.json меняется не чаще раза в день,
    # если на сайте ничего не происходит, — история коммитов не разрастается
    state.update({"fails": 0, "last_ok": today,
                  "book": {key(r): r for r in book}, "plan": {key(r): r for r in plan}})
    _save(state)
    print(f"ok: book={len(book)} plan_future={sum(1 for r in plan if is_future(r))} "
          f"alerts={len(freed)}/{len(opened)}/{len(new_plan)}")
    return 0


def _save(state):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


def loop(minutes, every):
    """Проверять каждые `every` секунд в течение `minutes` минут (один долгий запуск в GitHub Actions)."""
    import time
    end = time.monotonic() + minutes * 60
    n = 0
    while True:
        n += 1
        try:
            main()
        except Exception as e:  # одна неудачная проверка не должна ронять весь цикл
            print(f"проверка #{n} упала: {type(e).__name__}")
        if time.monotonic() + every > end:
            break
        time.sleep(every)
    print(f"цикл завершён: {n} проверок")
    return 0


if __name__ == "__main__":
    # python3 monitor.py                       — одна проверка
    # python3 monitor.py --loop 340 --every 60  — проверка каждую минуту в течение 340 мин
    if "--loop" in sys.argv:
        a = sys.argv
        sys.exit(loop(float(a[a.index("--loop") + 1]),
                      int(a[a.index("--every") + 1]) if "--every" in a else 60))
    sys.exit(main())
