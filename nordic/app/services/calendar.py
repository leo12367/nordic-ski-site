import logging
import re
import time
from datetime import datetime, timedelta

import requests
from bs4 import BeautifulSoup

from app.db import connect

logger = logging.getLogger(__name__)


def get_event_type(name: str) -> str:
    name_lower = name.lower()
    if "кубок" in name_lower or "cup" in name_lower:
        return "cup"
    if "чемпионат" in name_lower or "championship" in name_lower:
        return "championship"
    if "марафон" in name_lower or "marathon" in name_lower:
        return "marathon"
    if "олимп" in name_lower or "olymp" in name_lower:
        return "olympic"
    return "other"


def parse_fis_calendar():
    events = []
    try:
        url = "https://www.fis-ski.com/DB/cross-country/calendar-results.html"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=10)
        response.encoding = "utf-8"
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, "html.parser")
            tables = soup.find_all("table", class_="table")
            for table in tables:
                for row in table.find_all("tr"):
                    cols = row.find_all("td")
                    if len(cols) >= 3:
                        text = row.get_text().strip()
                        if re.search(r"\d{1,2}\s+[а-я]+", text, re.IGNORECASE):
                            events.append(text[:200])
            if events:
                logger.info("Найдено %s событий на FIS", len(events))
        else:
            logger.warning("FIS ответил кодом %s", response.status_code)
    except Exception as e:
        logger.error("Ошибка парсинга FIS: %s", e)
    return events


def parse_flgr_calendar():
    events = []
    try:
        url = "https://www.flgr.ru/calendar/"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=10)
        response.encoding = "utf-8"
        if response.status_code == 200:
            soup = BeautifulSoup(response.text, "html.parser")
            items = soup.find_all("div", class_=re.compile(r"event|calendar|item"))
            for item in items:
                text = item.get_text().strip()
                if len(text) > 20 and re.search(r"\d{1,2}\s+[а-я]+", text, re.IGNORECASE):
                    events.append(text[:200])
            logger.info("Найдено %s событий на FLGR", len(events))
        else:
            logger.warning("FLGR ответил кодом %s", response.status_code)
    except Exception as e:
        logger.error("Ошибка парсинга FLGR: %s", e)
    return events


def generate_fallback_events():
    events = []
    today = datetime.now()
    base_date = today.replace(day=1)
    months = [
        "января",
        "февраля",
        "марта",
        "апреля",
        "мая",
        "июня",
        "июля",
        "августа",
        "сентября",
        "октября",
        "ноября",
        "декабря",
    ]
    for i in range(1, 7):
        event_date = base_date + timedelta(days=i * 7)
        month_str = months[event_date.month - 1]
        events.append(
            {
                "name": f"Кубок мира – этап {i}",
                "date": f"{event_date.day} {month_str} {event_date.year}",
                "place": "Лахти, Финляндия" if i % 2 else "Тюмень, Россия",
                "multiplier": 1.5,
            }
        )
    rus_date = base_date + timedelta(days=45)
    month_str = months[rus_date.month - 1]
    events.append(
        {
            "name": "Чемпионат России",
            "date": f"{rus_date.day} {month_str} {rus_date.year}",
            "place": "Малиновка, Россия",
            "multiplier": 1.8,
        }
    )
    return events


def parse_and_update_games():
    all_events = []

    fis_raw = parse_fis_calendar()
    if fis_raw:
        for text in fis_raw:
            parts = text.split(",")
            name = parts[0].strip() if parts else "Соревнование"
            place = parts[1].strip() if len(parts) > 1 else "Не указано"
            date_match = re.search(r"(\d{1,2})\s+([а-я]+)\s+(\d{4})", text, re.IGNORECASE)
            if date_match:
                date = f"{date_match.group(1)} {date_match.group(2)} {date_match.group(3)}"
            else:
                date = datetime.now().strftime("%d %B %Y")
            all_events.append({"name": name, "date": date, "place": place, "multiplier": 1.5})

    flgr_raw = parse_flgr_calendar()
    if flgr_raw:
        for text in flgr_raw:
            parts = text.split(",")
            name = parts[0].strip() if parts else "Соревнование"
            place = parts[1].strip() if len(parts) > 1 else "Россия"
            date_match = re.search(r"(\d{1,2})\s+([а-я]+)\s+(\d{4})", text, re.IGNORECASE)
            if date_match:
                date = f"{date_match.group(1)} {date_match.group(2)} {date_match.group(3)}"
            else:
                date = datetime.now().strftime("%d %B %Y")
            all_events.append({"name": name, "date": date, "place": place, "multiplier": 1.3})

    if not all_events:
        logger.warning("Не удалось получить данные из источников, использую тестовые события")
        all_events = generate_fallback_events()

    conn = connect()
    c = conn.cursor()
    c.execute('DELETE FROM games WHERE status = "finished" AND date(created_at) < date("now", "-30 days")')

    for ev in all_events[:20]:
        ev_type = get_event_type(ev["name"])
        c.execute("SELECT id FROM games WHERE event_name = ? AND event_date = ?", (ev["name"], ev["date"]))
        if not c.fetchone():
            event_id = f"auto_{int(time.time())}_{hash(ev['name']) % 10000}"
            c.execute(
                """
                INSERT INTO games (event_id, event_name, event_date, event_place, event_type, points_multiplier, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (event_id, ev["name"], ev["date"], ev["place"], ev_type, ev["multiplier"], "upcoming"),
            )
            logger.info("Добавлено новое событие: %s %s тип=%s", ev["name"], ev["date"], ev_type)

    conn.commit()
    conn.close()
    logger.info("Обновление календаря завершено")


def update_events_status():
    conn = connect()
    c = conn.cursor()
    current_date = datetime.now()
    c.execute("SELECT id, event_date, status FROM games")
    games = c.fetchall()
    months_map = {
        "января": 1,
        "февраля": 2,
        "марта": 3,
        "апреля": 4,
        "мая": 5,
        "июня": 6,
        "июля": 7,
        "августа": 8,
        "сентября": 9,
        "октября": 10,
        "ноября": 11,
        "декабря": 12,
    }
    for game_id, date_str, current_status in games:
        try:
            parts = date_str.split()
            if len(parts) >= 3:
                day = int(parts[0])
                month_name = parts[1].lower()
                year = int(parts[2])
                month = months_map.get(month_name, 1)
                event_date = datetime(year, month, day)
                if event_date > current_date:
                    new_status = "upcoming"
                elif event_date <= current_date and (current_date - event_date).days <= 2:
                    new_status = "active"
                else:
                    new_status = "finished"
                if new_status != current_status:
                    c.execute("UPDATE games SET status = ? WHERE id = ?", (new_status, game_id))
        except Exception as e:
            logger.error("Ошибка обработки даты %s: %s", date_str, e)
    conn.commit()
    conn.close()
    logger.info("Статусы событий обновлены")
