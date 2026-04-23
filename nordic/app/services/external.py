import json
import logging
import os
import re
from datetime import datetime
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from app.config import STATIC_DIR
from app.services.flgr_obzor import (
    fetch_obzor_list_page,
    parse_obzor_list_html,
    sync_flgr_obzor_to_db,
)

logger = logging.getLogger(__name__)

DATA_DIR = STATIC_DIR / "data"


def _ensure_data_dir():
    DATA_DIR.mkdir(parents=True, exist_ok=True)


def fetch_wikipedia_bio(athlete_name: str):
    try:
        search_name = athlete_name.replace(" ", "_")
        url = f"https://ru.wikipedia.org/api/rest_v1/page/summary/{search_name}"
        headers = {"User-Agent": "SkiFanApp/1.0 (contact@example.com)"}
        response = requests.get(url, headers=headers, timeout=5)
        if response.status_code == 200:
            data = response.json()
            extract = data.get("extract", "")
            thumbnail = data.get("thumbnail", {}).get("source", "")
            return {
                "bio": extract[:1000] + ("..." if len(extract) > 1000 else ""),
                "image": thumbnail,
                "wiki_url": data.get("content_urls", {}).get("desktop", {}).get("page", ""),
            }
        return {
            "bio": f"Биография для {athlete_name} временно отсутствует.",
            "image": "",
            "wiki_url": "",
        }
    except Exception as e:
        logger.error("Ошибка при запросе к Wikipedia для %s: %s", athlete_name, e)
        return {"bio": "Не удалось загрузить биографию.", "image": "", "wiki_url": ""}


def fetch_event_details(event_name, event_date, event_place):
    return {
        "weather": "Снег, -5°C",
        "participants": [
            "Александр Большунов",
            "Сергей Устюгов",
            "Юлия Ступак",
            "Наталья Терентьева",
        ],
        "last_winner": "Александр Большунов" if "Большунов" in event_name else "Сергей Устюгов",
        "facts": [
            "Традиционная гонка с раздельным стартом",
            "Дистанция: 15 км",
            "Прошлогодний победитель: "
            + ("Александр Большунов" if "Большунов" in event_name else "Сергей Устюгов"),
        ],
    }


def fetch_wikipedia_team():
    try:
        url = "https://ru.wikipedia.org/wiki/Сборная_России_по_лыжным_гонкам"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=10)
        response.encoding = "utf-8"
        if response.status_code != 200:
            return None
        soup = BeautifulSoup(response.text, "html.parser")
        tables = soup.find_all("table", {"class": "wikitable"})
        team_data = {
            "men": {},
            "women": {},
            "excluded": [],
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        for table in tables:
            table_text = table.get_text().lower()
            if "мужчины" in table_text or "men" in table_text:
                rows = table.find_all("tr")[1:]
                current_group = "Основной состав"
                for row in rows:
                    cols = row.find_all("td")
                    if len(cols) >= 2:
                        name = cols[0].get_text().strip()
                        if name and len(name) > 3:
                            team_data["men"].setdefault(current_group, []).append(name)
            elif "женщины" in table_text or "women" in table_text:
                rows = table.find_all("tr")[1:]
                current_group = "Основной состав"
                for row in rows:
                    cols = row.find_all("td")
                    if len(cols) >= 2:
                        name = cols[0].get_text().strip()
                        if name and len(name) > 3:
                            team_data["women"].setdefault(current_group, []).append(name)
        _ensure_data_dir()
        json_path = DATA_DIR / "team.json"
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(team_data, f, ensure_ascii=False, indent=2)
        logger.info("Данные состава обновлены с Wikipedia")
        return team_data
    except Exception as e:
        logger.error("Ошибка при парсинге Wikipedia: %s", e)
        return None


def fetch_athlete_biography(athlete_name):
    try:
        search_name = athlete_name.replace(" ", "_")
        url = f"https://ru.wikipedia.org/wiki/{search_name}"
        headers = {"User-Agent": "Mozilla/5.0"}
        response = requests.get(url, headers=headers, timeout=10)
        response.encoding = "utf-8"
        if response.status_code != 200:
            return None
        soup = BeautifulSoup(response.text, "html.parser")
        infobox = soup.find("table", {"class": "infobox"})
        bio_data = {
            "name": athlete_name,
            "birth_date": None,
            "birth_place": None,
            "club": None,
            "coach": None,
            "achievements": [],
        }
        if infobox:
            for row in infobox.find_all("tr"):
                text = row.get_text().strip()
                tl = text.lower()
                if "родился" in tl or "род." in tl:
                    bio_data["birth_date"] = text
                elif "клуб" in tl:
                    bio_data["club"] = text
                elif "тренер" in tl:
                    bio_data["coach"] = text
        content = soup.find("div", {"class": "mw-parser-output"})
        if content:
            for p in content.find_all("p")[:3]:
                bio_data["achievements"].append(p.get_text()[:200])
        _ensure_data_dir()
        bio_path = DATA_DIR / "biographies.json"
        if bio_path.exists():
            with open(bio_path, "r", encoding="utf-8") as f:
                bios = json.load(f)
        else:
            bios = {}
        bios[athlete_name] = bio_data
        with open(bio_path, "w", encoding="utf-8") as f:
            json.dump(bios, f, ensure_ascii=False, indent=2)
        logger.info("Биография %s обновлена", athlete_name)
        return bio_data
    except Exception as e:
        logger.error("Ошибка при получении биографии %s: %s", athlete_name, e)
        return None


def fetch_all_biographies():
    try:
        json_path = DATA_DIR / "team.json"
        if not json_path.exists():
            return
        with open(json_path, "r", encoding="utf-8") as f:
            team_data = json.load(f)
        all_athletes = []
        for _group, athletes in team_data.get("men", {}).items():
            all_athletes.extend(athletes)
        for _group, athletes in team_data.get("women", {}).items():
            all_athletes.extend(athletes)
        for athlete in all_athletes[:5]:
            fetch_athlete_biography(athlete)
        logger.info("Биографии обновлены для %s спортсменов", len(all_athletes))
    except Exception as e:
        logger.error("Ошибка при обновлении биографий: %s", e)


def _append_unique_news(bucket: list, seen: set, title: str, source: str, url: str, date_str: str, image_url: str = ""):
    key = (url or "").strip().lower().rstrip("/")
    if not title or not key or key in seen:
        return
    seen.add(key)
    row = {
        "title": title.strip(),
        "source": source,
        "url": url.strip(),
        "date": date_str or datetime.now().strftime("%d.%m.%Y"),
    }
    if image_url:
        row["image_url"] = image_url.strip()
    bucket.append(row)


def fetch_sports_news():
    """Заполняет news.json: в первую очередь ФЛГР «Обзор СМИ» (стабильная вёрстка), затем легаси-парсинг порталов."""
    all_news: list = []
    seen: set = set()
    try:
        try:
            pages = max(1, min(5, int(os.environ.get("FLGR_NEWS_JSON_PAGES", "2"))))
        except ValueError:
            pages = 2

        for p in range(1, pages + 1):
            html = fetch_obzor_list_page(p)
            if not html:
                if p == 1:
                    logger.warning("ФЛГР обзор СМИ: пустой ответ (стр. %s)", p)
                break
            rows = parse_obzor_list_html(html)
            if not rows:
                if p == 1:
                    logger.warning("ФЛГР обзор СМИ: не найдены элементы списка (стр. %s)", p)
                break
            for row in rows:
                u = (row.get("source_url") or "").strip()
                if not u:
                    continue
                _append_unique_news(
                    all_news,
                    seen,
                    row.get("title") or "",
                    "https://www.flgr.ru/news/obzor_smi/",
                    u,
                    row.get("date") or "—",
                    (row.get("image_url") or "").strip(),
                )

        news_sources = [
            "https://www.sport-express.ru/skiing/",
            "https://www.championat.com/skiing/",
            "https://rsport.ria.ru/skiing/",
        ]
        for source in news_sources:
            try:
                headers = {"User-Agent": "Mozilla/5.0 (compatible; NordicNews/1.0)"}
                response = requests.get(source, headers=headers, timeout=12)
                response.encoding = response.apparent_encoding or "utf-8"
                if response.status_code != 200:
                    continue
                if len(response.text) < 5000:
                    continue
                soup = BeautifulSoup(response.text, "html.parser")
                titles = soup.find_all(["h2", "h3", "a"], class_=re.compile("title|news|item"))
                for title in titles[:20]:
                    text = title.get_text(strip=True)
                    tl = text.lower()
                    if not text or len(text) < 18:
                        continue
                    if not ("лыж" in tl or "гонк" in tl or "спринт" in tl or "лыжн" in tl or "большунов" in tl):
                        continue
                    href = ""
                    if getattr(title, "name", None) == "a":
                        raw_href = (title.get("href") or "").strip()
                        if raw_href and not raw_href.startswith("#"):
                            href = urljoin(source, raw_href)
                    u = href or source
                    _append_unique_news(
                        all_news,
                        seen,
                        text,
                        source,
                        u,
                        datetime.now().strftime("%d.%m.%Y"),
                    )
            except Exception as e:
                logger.debug("Легаси-парсинг новостей %s: %s", source, e)
                continue

        _ensure_data_dir()
        news_path = DATA_DIR / "news.json"
        if not all_news and news_path.exists():
            try:
                with open(news_path, "r", encoding="utf-8") as f:
                    prev = json.load(f)
                if isinstance(prev, list) and prev:
                    logger.warning(
                        "Новости не получены (сеть/парсер), оставляем предыдущий news.json (%s шт.)",
                        len(prev),
                    )
                    return prev
            except Exception:
                pass
        with open(news_path, "w", encoding="utf-8") as f:
            json.dump(all_news, f, ensure_ascii=False, indent=2)
        logger.info("Новости обновлены, записей: %s", len(all_news))
        return all_news
    except Exception as e:
        logger.error("Ошибка при получении новостей: %s", e)
        return []


def update_all_athletes_wiki():
    """
    Обновляет bio, wiki_url и photo_url для всех спортсменов в БД,
    используя данные из Wikipedia.
    Возвращает количество обновлённых записей.
    """
    from app.db import connect

    conn = connect()
    c = conn.cursor()
    c.execute("SELECT id, name FROM athletes")
    athletes = c.fetchall()
    updated = 0
    for athlete_id, name in athletes:
        data = fetch_wikipedia_bio(name)
        if data:
            c.execute(
                """
                UPDATE athletes
                SET bio = ?, wiki_url = ?
                WHERE id = ?
                """,
                (data["bio"], data["wiki_url"], athlete_id),
            )
            updated += 1
    conn.commit()
    conn.close()
    logger.info("Обновлены данные Wikipedia для %d спортсменов", updated)
    return updated


def auto_update_all():
    from app.services.calendar import parse_and_update_games, update_events_status

    logger.info("Запуск автоматического обновления данных...")
    parse_and_update_games()
    fetch_wikipedia_team()
    fetch_all_biographies()
    fetch_sports_news()
    try:
        sync_flgr_obzor_to_db()
    except Exception as e:
        logger.warning("Синхронизация обзора СМИ ФЛГР пропущена: %s", e)
    update_events_status()
    # Обновляем Wikipedia данные для спортсменов при каждом автообновлении
    update_all_athletes_wiki()
    logger.info("Автоматическое обновление завершено")