from __future__ import annotations

import logging
from typing import Optional
import sqlite3
import time
from datetime import datetime

logger = logging.getLogger(__name__)

_database_path: Optional[str] = None


def set_database_path(path: str) -> None:
    global _database_path
    _database_path = path


def connect() -> sqlite3.Connection:
    if not _database_path:
        raise RuntimeError("База не настроена: вызовите set_database_path из create_app")
    return sqlite3.connect(_database_path)


def init_db() -> None:
    conn = connect()
    c = conn.cursor()

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            email TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            birth_date TEXT,
            notifications BOOLEAN DEFAULT 1,
            email_notifications BOOLEAN DEFAULT 1,
            points INTEGER DEFAULT 0,
            correct_predictions INTEGER DEFAULT 0,
            total_predictions INTEGER DEFAULT 0,
            perfect_podiums INTEGER DEFAULT 0,
            last_login TIMESTAMP,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS games (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT UNIQUE NOT NULL,
            event_name TEXT NOT NULL,
            event_date TEXT NOT NULL,
            event_place TEXT NOT NULL,
            winner TEXT,
            second TEXT,
            third TEXT,
            status TEXT DEFAULT 'upcoming',
            event_type TEXT DEFAULT 'other',
            points_multiplier REAL DEFAULT 1.0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            finished_at TIMESTAMP
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS event_comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            event_id TEXT NOT NULL,
            comment TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            game_id INTEGER NOT NULL,
            winner TEXT NOT NULL,
            second TEXT,
            third TEXT,
            points INTEGER DEFAULT 0,
            is_correct BOOLEAN DEFAULT 0,
            perfect_podium BOOLEAN DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id),
            FOREIGN KEY (game_id) REFERENCES games (id),
            UNIQUE(user_id, game_id)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS achievements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            achievement_key TEXT NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            icon TEXT NOT NULL,
            points_awarded INTEGER DEFAULT 0,
            earned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id),
            UNIQUE(user_id, achievement_key)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS points_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            points_change INTEGER NOT NULL,
            total_points INTEGER NOT NULL,
            source TEXT NOT NULL,
            source_id INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS user_settings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            show_in_rating BOOLEAN DEFAULT 1,
            receive_notifications BOOLEAN DEFAULT 1,
            theme TEXT DEFAULT 'light',
            language TEXT DEFAULT 'ru',
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS news (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            news_key TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            image_url TEXT,
            date TEXT NOT NULL,
            category TEXT,
            views INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS biographies (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            athlete_name TEXT UNIQUE NOT NULL,
            birth_date TEXT,
            birth_place TEXT,
            club TEXT,
            coach TEXT,
            achievements TEXT,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS athletes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            team TEXT NOT NULL,
            coach_group TEXT NOT NULL,
            bio TEXT,
            image_url TEXT,
            wiki_url TEXT,
            is_active BOOLEAN DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """
    )

    c.execute("PRAGMA table_info(athletes)")
    columns = [col[1] for col in c.fetchall()]
    if "region" not in columns:
        c.execute("ALTER TABLE athletes ADD COLUMN region TEXT")

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS athlete_achievements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            athlete_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            date TEXT,
            description TEXT,
            FOREIGN KEY (athlete_id) REFERENCES athletes (id)
        )
    """
    )

    c.execute(
        """
        CREATE TABLE IF NOT EXISTS _migrations (
            id TEXT PRIMARY KEY
        )
    """
    )

    conn.commit()
    conn.close()
    logger.info("База данных инициализирована")


def seed_athlete_achievements_if_empty() -> None:
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM athlete_achievements")
    if c.fetchone()[0] > 0:
        conn.close()
        return
    c.execute("SELECT id, name FROM athletes")
    athletes = c.fetchall()
    regions = [
        "Тюменская обл.",
        "Архангельская обл.",
        "Москва",
        "Респ. Коми",
        "Красноярский край",
    ]
    for i, (aid, _name) in enumerate(athletes):
        region = regions[i % len(regions)]
        c.execute("UPDATE athletes SET region = ? WHERE id = ?", (region, aid))
        if i % 3 == 0:
            c.execute(
                """
                INSERT INTO athlete_achievements (athlete_id, title, date, description)
                VALUES (?, ?, ?, ?)
            """,
                (aid, "Победитель этапа Кубка мира", "2025-01-15", "Спринт, классика"),
            )
            c.execute(
                """
                INSERT INTO athlete_achievements (athlete_id, title, date, description)
                VALUES (?, ?, ?, ?)
            """,
                (aid, "Серебро Чемпионата России", "2024-12-10", "15 км, свободный стиль"),
            )
    conn.commit()
    conn.close()


def init_games(get_event_type_fn, generate_fallback_events_fn) -> None:
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM games")
    count = c.fetchone()[0]
    if count == 0:
        fallback = generate_fallback_events_fn()
        for ev in fallback:
            ev_type = get_event_type_fn(ev["name"])
            event_id = f"fallback_{int(time.time())}_{hash(ev['name']) % 10000}"
            c.execute(
                """
                INSERT INTO games (event_id, event_name, event_date, event_place, event_type, points_multiplier, status)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    event_id,
                    ev["name"],
                    ev["date"],
                    ev["place"],
                    ev_type,
                    ev["multiplier"],
                    "upcoming",
                ),
            )
        conn.commit()
    conn.close()


def init_achievements() -> None:
    conn = connect()
    c = conn.cursor()
    c.execute(
        """
        CREATE TABLE IF NOT EXISTS achievements_list (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            achievement_key TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            description TEXT NOT NULL,
            icon TEXT NOT NULL,
            points_bonus INTEGER DEFAULT 0
        )
    """
    )
    c.execute("DELETE FROM achievements_list")
    achievements_data = [
        ("first_prediction", "Новичок", "Сделать первый прогноз", "", 10),
        ("five_predictions", "Активный", "Сделать 5 прогнозов", "", 20),
        ("ten_predictions", "Эксперт", "Сделать 10 прогнозов", "", 30),
        ("first_correct", "Меткий", "Первый правильный прогноз", "", 15),
        ("five_correct", "Снайпер", "5 правильных прогнозов", "", 25),
        ("ten_correct", "Мастер", "10 правильных прогнозов", "", 50),
        ("perfect_podium", "Ясновидящий", "Угадать точный подиум", "", 100),
        ("three_perfect", "Пророк", "3 точных подиума", "", 200),
        ("hundred_points", "Легенда", "Набрать 100 баллов", "", 0),
        ("five_hundred_points", "Миф", "Набрать 500 баллов", "", 0),
        ("thousand_points", "Бог", "Набрать 1000 баллов", "", 0),
    ]
    for ach in achievements_data:
        c.execute(
            """
            INSERT OR REPLACE INTO achievements_list (achievement_key, name, description, icon, points_bonus)
            VALUES (?, ?, ?, ?, ?)
        """,
            ach,
        )
    conn.commit()
    conn.close()


def init_news() -> None:
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM news")
    count = c.fetchone()[0]
    if count == 0:
        current_date = datetime.now()
        news_data = [
            (
                "preparation",
                "Подготовка к сезону",
                "Сборная завершила учебно‑тренировочные сборы в горах и перешла к ледовым тренировкам.",
                "/static/images/news/season-prep.jpg",
                f"{current_date.day} марта 2026",
                "Тренировки",
            ),
            (
                "juniors",
                "Юниоры дебютируют",
                "В расширенный список вошли молодые гонщики — им дадут шанс на этапах Кубка Европы.",
                "/static/images/news/juniors.jpg",
                f"{max(1, current_date.day - 2)} марта 2026",
                "Молодежь",
            ),
            (
                "olympics",
                "Цель — Олимпиада",
                "Тренерский штаб обозначил приоритет: подготовка к следующей зимней Олимпиаде.",
                "/static/images/news/olympics.jpg",
                f"{max(1, current_date.day - 5)} марта 2026",
                "Олимпиада",
            ),
            (
                "spring-starts",
                "Весенние старты в Тюмени",
                "В апреле пройдут традиционные соревнования на призы губернатора. Участвуют сильнейшие лыжники страны.",
                "/static/images/news/juniors.jpg",
                "апреля 2026",
                "Сезон",
            ),
            (
                "worldcup-calendar",
                "Этапы Кубка мира 2026/2027",
                "Опубликован предварительный календарь нового сезона. Следите за обновлениями расписания.",
                "/static/images/olympics.jpg",
                "марта 2026",
                "Кубок мира",
            ),
            (
                "world-championship-2027",
                "Чемпионат мира 2027: первые детали",
                "Стали известны сроки проведения чемпионата в Тронхейме. Сборная готовится к отбору.",
                "/static/images/future.jpg",
                "марта 2026",
                "Чемпионат мира",
            ),
        ]
        for news in news_data:
            c.execute(
                """
                INSERT OR IGNORE INTO news (news_key, title, content, image_url, date, category)
                VALUES (?, ?, ?, ?, ?, ?)
            """,
                news,
            )
        conn.commit()
    conn.close()


def init_athletes() -> None:
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM athletes")
    if c.fetchone()[0] > 0:
        conn.close()
        return

    athletes_data = [
        ("Александр Большунов", "men", "Бородавко / Жмурко", True),
        ("Артём Мальцев", "men", "Бородавко / Жмурко", True),
        ("Егор Митрошин", "men", "Бородавко / Жмурко", True),
        ("Денис Спицов", "men", "Бородавко / Жмурко", True),
        ("Алексей Червоткин", "men", "Бородавко / Жмурко", True),
        ("Сергей Ардашев", "men", "Сорина / Черноусова", True),
        ("Александр Бакуров", "men", "Сорина / Черноусова", True),
        ("Сергей Волков", "men", "Сорина / Черноусова", True),
        ("Никита Денисов", "men", "Сорина / Черноусова", True),
        ("Савелий Коростелёв", "men", "Сорина / Черноусова", True),
        ("Александр Терентьев", "men", "Сорина / Черноусова", True),
        ("Константин Тиунов", "men", "Сорина / Черноусова", True),
        ("Иван Якимушкин", "men", "Сорина / Черноусова", True),
        ("Сергей Устюгов", "men", "Сорина / Черноусова", True),
        ("Иван Горбунов", "men", "Перевозчикова / Акимова", True),
        ("Дмитрий Жуль", "men", "Перевозчикова / Акимова", True),
        ("Сергей Забалуев", "men", "Перевозчикова / Акимова", True),
        ("Павел Козадаев", "men", "Перевозчикова / Акимова", True),
        ("Илья Семиков", "men", "Перевозчикова / Акимова", True),
        ("Александр Ившин", "men", "Седова", True),
        ("Платон Исламшин", "men", "Седова", True),
        ("Кирилл Кочегаров", "men", "Седова", True),
        ("Вячеслав Мамичев", "men", "Седова", True),
        ("Владислав Осипов", "men", "Седова", True),
        ("Дмитрий Пузанов", "men", "Седова", True),
        ("Никита Радионов", "men", "Седова", True),
        ("Павел Соловьёв", "men", "Седова", True),
        ("Илья Чертков", "men", "Седова", True),
        ("Алёна Баранова", "women", "Бородавко / Жмурко", True),
        ("Мария Истомина", "women", "Бородавко / Жмурко", True),
        ("Елизавета Пантрина", "women", "Бородавко / Жмурко", True),
        ("Анастасия Фалеева", "women", "Бородавко / Жмурко", True),
        ("Дарья Непряева", "women", "Сорина / Черноусова", True),
        ("Татьяна Сорина", "women", "Сорина / Черноусова", True),
        ("Вероника Степанова", "women", "Сорина / Черноусова", True),
        ("Юлия Ступак", "women", "Сорина / Черноусова", True),
        ("Наталья Терентьева", "women", "Сорина / Черноусова", True),
        ("Лидия Горбунова", "women", "Перевозчикова / Акимова", True),
        ("Дарья Канева", "women", "Перевозчикова / Акимова", True),
        ("Евгения Крупицкая", "women", "Перевозчикова / Акимова", True),
        ("Екатерина Смирнова", "women", "Перевозчикова / Акимова", True),
        ("Полина Волкова", "women", "Перевозчикова / Акимова", True),
        ("Анастасия Кулешова", "women", "Седова", True),
        ("Екатерина Никитина", "women", "Седова", True),
        ("Руслана Дьякова", "women", "Нутрихина", True),
        ("Арина Каличева", "women", "Нутрихина", True),
        ("Елизавета Маслакова", "women", "Нутрихина", True),
        ("Алина Пеклецова", "women", "Нутрихина", True),
        ("Арина Рощина", "women", "Нутрихина", True),
        ("Екатерина Шибекина", "women", "Нутрихина", True),
        ("Ксения Шорохова", "women", "Нутрихина", True),
    ]

    for name, team, coach, active in athletes_data:
        short_bio = f"Спортсмен сборной России: {name}."
        c.execute(
            """
            INSERT INTO athletes (name, team, coach_group, bio, image_url, wiki_url, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
            (name, team, coach, short_bio, "", "", 1 if active else 0),
        )

    excluded = [
        ("Ермил Вокуев", "men", "Исключён"),
        ("Илья Порошкин", "men", "Исключён"),
        ("Антон Тимашов", "men", "Исключён"),
        ("Анастасия Прокофьева", "women", "Исключён"),
        ("Олеся Ляшенко", "women", "Исключён"),
        ("Карина Гончарова", "women", "Исключён"),
        ("Екатерина Евтягина", "women", "Исключён"),
        ("Егор Гусак", "men", "Исключён"),
        ("Даниил Муралеев", "men", "Исключён"),
        ("Данил Нечипоренко", "men", "Исключён"),
        ("Илья Трегубов", "men", "Исключён"),
    ]
    for name, team, coach in excluded:
        c.execute("SELECT id FROM athletes WHERE name = ?", (name,))
        if not c.fetchone():
            short_bio = f"Спортсмен ({coach}): {name}."
            c.execute(
                """
                INSERT INTO athletes (name, team, coach_group, bio, image_url, wiki_url, is_active)
                VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
                (name, team, coach, short_bio, "", ""),
            )

    conn.commit()
    conn.close()
    logger.info("Таблица спортсменов заполнена.")


def migrate_news_catalog_once() -> None:
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT 1 FROM _migrations WHERE id = ?", ("news_catalog_v1",))
    if c.fetchone():
        conn.close()
        return
    rows = [
        (
            "spring-starts",
            "Весенние старты в Тюмени",
            "В апреле пройдут традиционные соревнования на призы губернатора. Участвуют сильнейшие лыжники страны.",
            "/static/images/news/juniors.jpg",
            "апреля 2026",
            "Сезон",
        ),
        (
            "worldcup-calendar",
            "Этапы Кубка мира 2026/2027",
            "Опубликован предварительный календарь нового сезона. Следите за обновлениями расписания.",
            "/static/images/olympics.jpg",
            "марта 2026",
            "Кубок мира",
        ),
        (
            "world-championship-2027",
            "Чемпионат мира 2027: первые детали",
            "Стали известны сроки проведения чемпионата в Тронхейме. Сборная готовится к отбору.",
            "/static/images/future.jpg",
            "марта 2026",
            "Чемпионат мира",
        ),
    ]
    for row in rows:
        c.execute(
            """
            INSERT OR IGNORE INTO news (news_key, title, content, image_url, date, category)
            VALUES (?, ?, ?, ?, ?, ?)
        """,
            row,
        )
    c.execute("INSERT INTO _migrations (id) VALUES (?)", ("news_catalog_v1",))
    conn.commit()
    conn.close()


def init_all_data(get_event_type_fn, generate_fallback_events_fn) -> None:
    init_db()
    migrate_news_catalog_once()
    init_games(get_event_type_fn, generate_fallback_events_fn)
    init_achievements()
    init_news()
    init_athletes()
    seed_athlete_achievements_if_empty()
