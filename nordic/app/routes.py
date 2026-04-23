import json
import re
from datetime import datetime
from typing import Optional
from urllib.parse import unquote, urlparse

from flask import (
    Flask,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

import sqlite3

from app.config import STATIC_DIR
from app.db import connect
from app.gamification import add_points, check_all_achievements, get_top_users
from app.services.calendar import parse_and_update_games, update_events_status
from app.services.external import (
    auto_update_all,
    fetch_event_details,
    fetch_sports_news,
    update_all_athletes_wiki,
)


def _excerpt_from_news_content(raw: str, max_len: int = 160) -> str:
    if not raw:
        return ""
    plain = re.sub(r"<[^>]+>", " ", raw)
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) <= max_len:
        return plain
    cut = plain[:max_len].rstrip()
    sp = cut.rfind(" ")
    if sp > max_len // 2:
        cut = cut[:sp]
    return cut + "…"


def _normalize_email(raw: Optional[str]) -> str:
    return (raw or "").strip().lower()


def _normalize_username(raw: Optional[str]) -> str:
    return (raw or "").strip()


def _username_valid(username: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-zА-Яа-яЁё0-9]{3,20}", username))


def _safe_next(target: Optional[str]) -> Optional[str]:
    if not target:
        return None
    u = target.strip()
    if not u.startswith("/") or u.startswith("//"):
        return None
    return u


def _media_url_fingerprint(url: Optional[str]) -> str:
    if not url:
        return ""
    u = unquote(str(url).strip())
    p = urlparse(u)
    netloc = (p.netloc or "").lower()
    path = (p.path or "").lower().rstrip("/")
    return f"{netloc}{path}"


def _body_contains_same_image(lead_url: str, html_body: Optional[str]) -> bool:
    if not lead_url or not html_body:
        return False
    target = _media_url_fingerprint(lead_url)
    if not target:
        return False
    for m in re.finditer(r"src\s*=\s*[\"']([^\"']+)[\"']", html_body, re.I):
        if _media_url_fingerprint(m.group(1)) == target:
            return True
    return False


def _load_auto_news_items(limit: int = 12):
    """Новости с главной: из static/data/news.json (парсер), не из SQLite."""
    news_path = STATIC_DIR / "data" / "news.json"
    if not news_path.exists():
        return []
    try:
        with open(news_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        raw = data["items"]
    elif isinstance(data, list):
        raw = data
    else:
        raw = []
    default_img = "/static/images/news/juniors.jpg"
    out = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        if not title:
            continue
        src = (it.get("source") or "").strip()
        host = ""
        if src:
            try:
                host = (urlparse(src).netloc or "").lower()
                if host.startswith("www."):
                    host = host[4:]
                host = host or "СМИ"
            except Exception:
                host = "СМИ"
        link = (it.get("url") or it.get("link") or "").strip() or src
        if link and not link.startswith(("http://", "https://")):
            link = ""
        excerpt = _excerpt_from_news_content(title)
        if not excerpt:
            excerpt = title[:160] + ("…" if len(title) > 160 else "")
        out.append(
            {
                "title": title,
                "excerpt": excerpt,
                "image": (it.get("image_url") or "").strip() or default_img,
                "date": it.get("date") or "—",
                "category": host or "Лента",
                "link_url": link,
            }
        )
        if len(out) >= limit:
            break
    return out


def register_routes(app: Flask) -> None:
    @app.route("/")
    def index():
        conn = connect()
        c = conn.cursor()
        news_items = _load_auto_news_items(12)
        c.execute("SELECT COUNT(*) FROM athletes WHERE is_active = 1")
        athletes_active = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM games WHERE status IN ('upcoming', 'active')")
        games_open = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM games")
        games_total = c.fetchone()[0]
        c.execute(
            """
            SELECT id, event_id, event_name, event_date, event_place, status, event_type
            FROM games
            WHERE status IN ('upcoming', 'active')
            ORDER BY event_date
            LIMIT 6
        """
        )
        upcoming_raw = c.fetchall()
        upcoming_games = [
            {
                "id": r[0],
                "event_id": r[1],
                "name": r[2],
                "date": r[3],
                "place": r[4],
                "status": r[5],
                "type": r[6] or "other",
            }
            for r in upcoming_raw
        ]
        c.execute(
            """
            SELECT username, points FROM users
            WHERE points > 0
            ORDER BY points DESC
            LIMIT 5
        """
        )
        top_users = [{"username": r[0], "points": r[1]} for r in c.fetchall()]
        conn.close()
        return render_template(
            "index.html",
            news_items=news_items,
            athletes_active=athletes_active,
            games_open=games_open,
            games_total=games_total,
            upcoming_games=upcoming_games,
            top_users=top_users,
        )

    @app.route("/team.html")
    def team():
        conn = connect()
        c = conn.cursor()
        c.execute(
            "SELECT id, name, team, coach_group, is_active FROM athletes ORDER BY team, coach_group, name"
        )
        athletes_raw = c.fetchall()
        c.execute("SELECT COUNT(*) FROM athletes WHERE team = 'men' AND is_active = 1")
        men_count = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM athletes WHERE team = 'women' AND is_active = 1")
        women_count = c.fetchone()[0]
        c.execute(
            "SELECT COUNT(DISTINCT coach_group) FROM athletes WHERE is_active = 1"
        )
        coach_groups = c.fetchone()[0]
        c.execute(
            """
            SELECT region, COUNT(*) FROM athletes
            WHERE is_active = 1 AND region IS NOT NULL AND TRIM(region) != ''
            GROUP BY region
            ORDER BY COUNT(*) DESC
        """
        )
        region_breakdown = [{"region": r[0], "count": r[1]} for r in c.fetchall()]
        regions_distinct = len(region_breakdown)
        conn.close()
        athletes = [
            {
                "id": a[0],
                "name": a[1],
                "team": a[2],
                "coach_group": a[3],
                "is_active": a[4],
            }
            for a in athletes_raw
        ]
        return render_template(
            "team.html",
            athletes=athletes,
            men_count=men_count,
            women_count=women_count,
            coach_groups=coach_groups,
            regions_distinct=regions_distinct,
            region_breakdown=region_breakdown,
        )

    @app.route("/athlete/<int:athlete_id>")
    def athlete_detail(athlete_id):
        conn = connect()
        c = conn.cursor()
        c.execute(
            "SELECT id, name, team, coach_group, bio, image_url, wiki_url, is_active FROM athletes WHERE id = ?",
            (athlete_id,),
        )
        athlete = c.fetchone()
        if not athlete:
            conn.close()
            flash("Спортсмен не найден", "danger")
            return redirect(url_for("team"))

        # Если биография пуста, пробуем получить из Wikipedia и обновить БД
        if not athlete[4] or athlete[4].strip() == "":
            from app.services.external import fetch_wikipedia_bio
            wiki_data = fetch_wikipedia_bio(athlete[1])
            if wiki_data:
                c.execute(
                    """
                    UPDATE athletes
                    SET bio = ?, wiki_url = ?
                    WHERE id = ?
                    """,
                    (wiki_data["bio"], wiki_data["wiki_url"], athlete_id),
                )
                conn.commit()
                # перечитываем обновлённую запись
                c.execute(
                    "SELECT id, name, team, coach_group, bio, image_url, wiki_url, is_active FROM athletes WHERE id = ?",
                    (athlete_id,),
                )
                athlete = c.fetchone()
        conn.close()
        return render_template("athlete_detail.html", athlete=athlete)

    @app.route("/events.html")
    def events():
        update_events_status()
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            SELECT id, event_id, event_name, event_date, event_place,
                   winner, second, third, status, event_type, points_multiplier
            FROM games
            ORDER BY event_date
        """
        )
        rows = c.fetchall()
        games = []
        for r in rows:
            games.append(
                {
                    "id": r[0],
                    "event_id": r[1],
                    "name": r[2],
                    "date": r[3],
                    "place": r[4],
                    "winner": r[5],
                    "second": r[6],
                    "third": r[7],
                    "status": r[8],
                    "type": r[9] or "other",
                    "multiplier": r[10],
                }
            )
        conn.close()
        now = datetime.now()
        return render_template("events.html", games=games, now=now)

    @app.route("/event/<event_id>/comments")
    def event_comments(event_id):
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT * FROM games WHERE event_id = ?", (event_id,))
        event = c.fetchone()
        if not event:
            conn.close()
            flash("Соревнование не найдено", "danger")
            return redirect(url_for("events"))
        details = fetch_event_details(event[2], event[3], event[4])
        c.execute(
            """
            SELECT event_comments.*, users.username
            FROM event_comments
            JOIN users ON event_comments.user_id = users.id
            WHERE event_id = ?
            ORDER BY created_at DESC
        """,
            (event_id,),
        )
        comments = c.fetchall()
        conn.close()
        return render_template("event_comments.html", event=event, comments=comments, details=details)

    @app.route("/event/<event_id>/comment/add", methods=["POST"])
    def add_event_comment(event_id):
        if "user_id" not in session:
            flash("Войдите, чтобы оставить комментарий", "danger")
            return redirect(url_for("login", next=request.full_path))
        comment = request.form["comment"]
        if not comment or len(comment.strip()) == 0:
            flash("Комментарий не может быть пустым", "danger")
            return redirect(url_for("event_comments", event_id=event_id))
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            INSERT INTO event_comments (user_id, event_id, comment)
            VALUES (?, ?, ?)
        """,
            (session["user_id"], event_id, comment),
        )
        conn.commit()
        conn.close()
        flash("Комментарий добавлен!", "success")
        return redirect(url_for("event_comments", event_id=event_id))

    @app.route("/games")
    def games_list():
        update_events_status()
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT * FROM games ORDER BY event_date")
        games = c.fetchall()
        user_predictions = {}
        if "user_id" in session:
            c.execute(
                "SELECT game_id, winner FROM predictions WHERE user_id = ?",
                (session["user_id"],),
            )
            for pred in c.fetchall():
                user_predictions[pred[0]] = pred[1]
        conn.close()
        return render_template("games_list.html", games=games, user_predictions=user_predictions)

    @app.route("/game/<int:game_id>")
    def game_detail(game_id):
        if "user_id" not in session:
            flash("Войдите, чтобы делать прогнозы", "warning")
            return redirect(url_for("login", next=request.full_path))
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT * FROM games WHERE id = ?", (game_id,))
        game = c.fetchone()
        if not game:
            conn.close()
            flash("Соревнование не найдено", "danger")
            return redirect(url_for("games_list"))
        c.execute(
            "SELECT * FROM predictions WHERE user_id = ? AND game_id = ?",
            (session["user_id"], game_id),
        )
        user_prediction = c.fetchone()
        c.execute("SELECT name FROM athletes WHERE is_active = 1 ORDER BY name")
        athletes = [row[0] for row in c.fetchall()]
        conn.close()
        return render_template(
            "game_detail.html", game=game, user_prediction=user_prediction, athletes=athletes
        )

    @app.route("/game/<int:game_id>/predict", methods=["POST"])
    def make_prediction(game_id):
        if "user_id" not in session:
            flash("Необходимо войти в аккаунт", "danger")
            return redirect(url_for("login", next=request.full_path))
        winner = request.form["winner"]
        second = request.form.get("second", "")
        third = request.form.get("third", "")
        conn = connect()
        c = conn.cursor()
        c.execute(
            "SELECT id FROM predictions WHERE user_id = ? AND game_id = ?",
            (session["user_id"], game_id),
        )
        existing = c.fetchone()
        if existing:
            c.execute(
                """
                UPDATE predictions
                SET winner = ?, second = ?, third = ?, updated_at = CURRENT_TIMESTAMP
                WHERE user_id = ? AND game_id = ?
            """,
                (winner, second, third, session["user_id"], game_id),
            )
            flash("Прогноз обновлен!", "success")
        else:
            c.execute(
                """
                INSERT INTO predictions (user_id, game_id, winner, second, third)
                VALUES (?, ?, ?, ?, ?)
            """,
                (session["user_id"], game_id, winner, second, third),
            )
            c.execute(
                """
                UPDATE users
                SET total_predictions = total_predictions + 1
                WHERE id = ?
            """,
                (session["user_id"],),
            )
            conn.commit()
            check_all_achievements(session["user_id"])
            flash("Прогноз сохранен!", "success")
        conn.commit()
        conn.close()
        return redirect(url_for("game_detail", game_id=game_id))

    @app.route("/game/<int:game_id>/results", methods=["POST"])
    def set_results(game_id):
        if "user_id" not in session or session["user_id"] != 1:
            flash("Доступ запрещен", "danger")
            return redirect(url_for("games_list"))
        winner = request.form["winner"]
        second = request.form["second"]
        third = request.form["third"]
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT points_multiplier FROM games WHERE id = ?", (game_id,))
        mult_row = c.fetchone()
        multiplier = mult_row[0] if mult_row else 1.0
        c.execute(
            """
            UPDATE games
            SET winner = ?, second = ?, third = ?, status = 'finished', finished_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """,
            (winner, second, third, game_id),
        )
        c.execute(
            "SELECT id, user_id, winner, second, third FROM predictions WHERE game_id = ?",
            (game_id,),
        )
        predictions = c.fetchall()
        for pred in predictions:
            pred_id, user_id, pred_winner, pred_second, pred_third = pred
            points = 0
            perfect = False
            if pred_winner == winner:
                points += int(10 * multiplier)
            if pred_second == second:
                points += int(5 * multiplier)
            if pred_third == third:
                points += int(3 * multiplier)
            if pred_winner == winner and pred_second == second and pred_third == third:
                points += int(20 * multiplier)
                perfect = True
            if points > 0:
                c.execute(
                    """
                    UPDATE predictions
                    SET points = ?, is_correct = 1, perfect_podium = ?
                    WHERE id = ?
                """,
                    (points, perfect, pred_id),
                )
                if perfect:
                    c.execute(
                        """
                        UPDATE users
                        SET correct_predictions = correct_predictions + 1,
                            perfect_podiums = perfect_podiums + 1
                        WHERE id = ?
                    """,
                        (user_id,),
                    )
                else:
                    c.execute(
                        """
                        UPDATE users
                        SET correct_predictions = correct_predictions + 1
                        WHERE id = ?
                    """,
                        (user_id,),
                    )
                conn.commit()
                add_points(user_id, points, "prediction", pred_id)
                check_all_achievements(user_id)
        conn.close()
        flash("Результаты сохранены, баллы начислены!", "success")
        return redirect(url_for("games_list"))

    @app.route("/achievements")
    def user_achievements():
        if "user_id" not in session:
            flash("Войдите, чтобы видеть достижения", "warning")
            return redirect(url_for("login", next=request.full_path))
        conn = connect()
        c = conn.cursor()
        c.execute(
            "SELECT * FROM achievements WHERE user_id = ? ORDER BY earned_at DESC",
            (session["user_id"],),
        )
        achievements = c.fetchall()
        c.execute("SELECT * FROM achievements_list ORDER BY points_bonus DESC")
        all_achievements = c.fetchall()
        conn.close()
        return render_template(
            "achievements.html", achievements=achievements, all_achievements=all_achievements
        )

    @app.route("/rating")
    def rating():
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            SELECT username, points, correct_predictions, total_predictions,
                   CASE
                       WHEN points >= 1000 THEN 'Легенда'
                       WHEN points >= 500 THEN 'Профессионал'
                       WHEN points >= 200 THEN 'Опытный'
                       WHEN points >= 50 THEN 'Любитель'
                       ELSE 'Новичок'
                   END as rank
            FROM users
            WHERE points > 0
            ORDER BY points DESC
            LIMIT 100
        """
        )
        top_users = c.fetchall()
        c.execute("SELECT COUNT(*) FROM users")
        total_users = c.fetchone()[0]
        c.execute("SELECT SUM(points) FROM users")
        total_points = c.fetchone()[0] or 0
        c.execute("SELECT AVG(points) FROM users WHERE points > 0")
        avg_points = c.fetchone()[0] or 0
        c.execute("SELECT COUNT(*) FROM games")
        games_count = c.fetchone()[0]
        conn.close()
        user_rank = None
        user_stats = None
        if "user_id" in session:
            conn = connect()
            c = conn.cursor()
            c.execute(
                """
                SELECT COUNT(*) + 1
                FROM users
                WHERE points > (SELECT points FROM users WHERE id = ?)
            """,
                (session["user_id"],),
            )
            user_rank = c.fetchone()[0]
            c.execute(
                "SELECT points, total_predictions FROM users WHERE id = ?",
                (session["user_id"],),
            )
            stats = c.fetchone()
            if stats:
                user_stats = {"points": stats[0], "predictions": stats[1]}
            conn.close()
        return render_template(
            "rating.html",
            top_users=top_users,
            total_users=total_users,
            total_points=total_points,
            avg_points=round(avg_points, 1),
            games_count=games_count,
            user_rank=user_rank,
            user_stats=user_stats,
        )

    @app.route("/api/top-users")
    def api_top_users():
        top_users = get_top_users(10)
        current_user = None
        if "user_id" in session:
            conn = connect()
            c = conn.cursor()
            c.execute(
                "SELECT points, total_predictions FROM users WHERE id = ?",
                (session["user_id"],),
            )
            user_data = c.fetchone()
            conn.close()
            if user_data:
                pts = user_data[0]
                if pts >= 1000:
                    rank = "Легенда"
                elif pts >= 500:
                    rank = "Профессионал"
                elif pts >= 200:
                    rank = "Опытный"
                elif pts >= 50:
                    rank = "Любитель"
                else:
                    rank = "Новичок"
                current_user = {
                    "points": user_data[0],
                    "predictions": user_data[1],
                    "rank": rank,
                }
        return jsonify({"top_users": top_users, "current_user": current_user})

    @app.route("/api/user-stats/<int:user_id>")
    def api_user_stats(user_id):
        if user_id != session.get("user_id") and session.get("user_id") != 1:
            return jsonify({"error": "Доступ запрещен"}), 403
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            SELECT points, correct_predictions, total_predictions, perfect_podiums, created_at
            FROM users WHERE id = ?
        """,
            (user_id,),
        )
        stats = c.fetchone()
        c.execute(
            """
            SELECT points_change, total_points, source, created_at
            FROM points_history
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT 20
        """,
            (user_id,),
        )
        history = c.fetchall()
        c.execute(
            """
            SELECT name, icon, earned_at
            FROM achievements
            WHERE user_id = ?
            ORDER BY earned_at DESC
        """,
            (user_id,),
        )
        achievements = c.fetchall()
        conn.close()
        return jsonify({"stats": stats, "history": history, "achievements": achievements})

    @app.route("/stats")
    def global_stats():
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT COUNT(*) FROM users")
        total_users = c.fetchone()[0]
        c.execute("SELECT COUNT(*) FROM predictions")
        total_predictions = c.fetchone()[0]
        c.execute("SELECT SUM(points) FROM users")
        total_points = c.fetchone()[0] or 0
        c.execute('SELECT COUNT(*) FROM games WHERE status = "finished"')
        finished_games = c.fetchone()[0]
        c.execute("SELECT AVG(points) FROM predictions WHERE points > 0")
        avg_points_per_prediction = c.fetchone()[0] or 0
        c.execute("SELECT COUNT(*) FROM predictions WHERE perfect_podium = 1")
        perfect_podiums = c.fetchone()[0]
        conn.close()
        return render_template(
            "stats.html",
            total_users=total_users,
            total_predictions=total_predictions,
            total_points=total_points,
            finished_games=finished_games,
            avg_points=round(avg_points_per_prediction, 1),
            perfect_podiums=perfect_podiums,
        )

    @app.route("/news/<news_key>")
    def news_detail(news_key):
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT * FROM news WHERE news_key = ?", (news_key,))
        news = c.fetchone()
        c.execute(
            """
            SELECT news_key, title, image_url, date
            FROM news
            WHERE news_key != ?
            ORDER BY
                CASE
                    WHEN date GLOB '??.??.????'
                    THEN substr(date, 7, 4) || '-' || substr(date, 4, 2) || '-' || substr(date, 1, 2)
                    ELSE ''
                END DESC,
                datetime(created_at) DESC,
                id DESC
            LIMIT 3
        """,
            (news_key,),
        )
        related = c.fetchall()
        if not news:
            conn.close()
            flash("Новость не найдена", "danger")
            return redirect(url_for("index"))
        c.execute(
            "UPDATE news SET views = COALESCE(views, 0) + 1 WHERE news_key = ?",
            (news_key,),
        )
        conn.commit()
        conn.close()
        lead_url = news[4] or ""
        body_html = news[3] or ""
        show_lead_image = bool(lead_url) and not _body_contains_same_image(lead_url, body_html)
        return render_template(
            "news_detail.html",
            news=news,
            related=related,
            show_lead_image=show_lead_image,
        )

    @app.route("/team-auto")
    def team_auto():
        json_path = STATIC_DIR / "data" / "team.json"
        team_data = {}
        if json_path.exists():
            with open(json_path, "r", encoding="utf-8") as f:
                team_data = json.load(f)
        return render_template("team_auto.html", team=team_data)

    @app.route("/news-auto")
    def news_auto():
        news_path = STATIC_DIR / "data" / "news.json"
        news = []
        if news_path.exists():
            with open(news_path, "r", encoding="utf-8") as f:
                news = json.load(f)
        return render_template("news_auto.html", news=news)

    @app.route("/debug-data")
    def debug_data():
        result = (
            "<h1>Собранные данные</h1>"
            "<style>body{font-family:Arial;padding:20px}pre{background:#f4f4f4;padding:10px}</style>"
        )
        data_dir = STATIC_DIR / "data"
        for name in ["team.json", "news.json", "biographies.json"]:
            path = data_dir / name
            result += f"<h2>{name}</h2>"
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                result += f"<p>Файл существует, размер: {path.stat().st_size} байт</p>"
                result += f"<pre>{json.dumps(data, ensure_ascii=False, indent=2)[:1000]}...</pre>"
            else:
                result += f"<p style='color:red'>Файл {name} не найден!</p>"
        return result

    @app.route("/create-test-data")
    def create_test_data_route():
        team_data = {
            "men": {
                "Бородавко / Жмурко": [
                    "Александр Большунов",
                    "Артём Мальцев",
                    "Денис Спицов",
                    "Алексей Червоткин",
                ],
                "Сорина / Черноусова": [
                    "Сергей Устюгов",
                    "Александр Терентьев",
                    "Иван Якимушкин",
                    "Савелий Коростелёв",
                ],
            },
            "women": {
                "Сорина / Черноусова": [
                    "Юлия Ступак",
                    "Наталья Терентьева",
                    "Татьяна Сорина",
                    "Вероника Степанова",
                ],
                "Бородавко / Жмурко": [
                    "Анастасия Фалеева",
                    "Мария Истомина",
                    "Алёна Баранова",
                ],
            },
            "excluded": ["Ермил Вокуев", "Илья Порошкин"],
            "last_update": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        data_dir = STATIC_DIR / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        with open(data_dir / "team.json", "w", encoding="utf-8") as f:
            json.dump(team_data, f, ensure_ascii=False, indent=2)
        news_data = [
            {
                "title": "Александр Большунов выиграл спринт на этапе Кубка России в Тюмени",
                "source": "Спорт-Экспресс",
                "date": datetime.now().strftime("%d.%m.%Y"),
            },
            {
                "title": "Сборная России по лыжным гонкам готовится к Олимпиаде 2026 в Италии",
                "source": "Чемпионат.com",
                "date": datetime.now().strftime("%d.%m.%Y"),
            },
            {
                "title": 'Юлия Ступак: "Чувствую себя отлично, готова к новым победам"',
                "source": "РИА Новости",
                "date": datetime.now().strftime("%d.%m.%Y"),
            },
        ]
        with open(data_dir / "news.json", "w", encoding="utf-8") as f:
            json.dump(news_data, f, ensure_ascii=False, indent=2)
        bios_data = {
            "Александр Большунов": {
                "name": "Александр Большунов",
                "birth_date": "31 декабря 1996",
                "birth_place": "пос. Подывотье, Брянская область",
                "club": "Динамо",
                "coach": "Юрий Бородавко",
                "achievements": ["Олимпийский чемпион 2022", "Обладатель Кубка мира"],
            }
        }
        with open(data_dir / "biographies.json", "w", encoding="utf-8") as f:
            json.dump(bios_data, f, ensure_ascii=False, indent=2)
        flash("Тестовые данные созданы", "success")
        return redirect(url_for("debug_data"))

    @app.route("/api/team-json")
    def get_team_json():
        json_path = STATIC_DIR / "data" / "team.json"
        if json_path.exists():
            with open(json_path, "r", encoding="utf-8") as f:
                return jsonify(json.load(f))
        return jsonify({"error": "Файл не найден"}), 404

    @app.route("/api/biography/<athlete_name>")
    def get_biography(athlete_name):
        bio_path = STATIC_DIR / "data" / "biographies.json"
        if bio_path.exists():
            with open(bio_path, "r", encoding="utf-8") as f:
                bios = json.load(f)
                return jsonify(bios.get(athlete_name, {}))
        return jsonify({"error": "Биография не найдена"}), 404

    @app.route("/api/news-auto")
    def get_auto_news():
        news_path = STATIC_DIR / "data" / "news.json"
        if news_path.exists():
            with open(news_path, "r", encoding="utf-8") as f:
                return jsonify(json.load(f))
        return jsonify([])

    @app.route("/api/news/refresh", methods=["POST"])
    def api_refresh_news():
        try:
            items = fetch_sports_news() or []
        except Exception as e:
            app.logger.warning("Обновление ленты новостей: %s", e)
            return jsonify({"ok": False, "error": "fetch_failed", "count": 0}), 500
        return jsonify({"ok": True, "count": len(items)})

    @app.route("/admin/update-all")
    def admin_update_all():
        if "user_id" not in session or session["user_id"] != 1:
            flash("Доступ запрещен", "danger")
            return redirect(url_for("index"))
        auto_update_all()
        flash("Все данные обновлены", "success")
        return redirect(url_for("index"))

    @app.route("/admin/update-athletes-wiki")
    def admin_update_athletes_wiki():
        """Обновить bio, wiki_url и photo_url для всех спортсменов из Wikipedia (только для админа)."""
        if "user_id" not in session or session["user_id"] != 1:
            flash("Доступ запрещён", "danger")
            return redirect(url_for("index"))
        updated = update_all_athletes_wiki()
        flash(f"Обновлено {updated} спортсменов данными из Wikipedia", "success")
        return redirect(url_for("team"))

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            username = _normalize_username(request.form.get("username"))
            email = _normalize_email(request.form.get("email"))
            password = request.form.get("password") or ""
            confirm_password = request.form.get("confirm_password") or ""
            birth_raw = (request.form.get("birth_date") or "").strip()
            birth_date = birth_raw if birth_raw else None
            notifications = 1 if request.form.get("notifications") else 0
            email_notifications = 1 if request.form.get("email_notifications") else 0

            if not _username_valid(username):
                flash("Имя пользователя: 3–20 символов, только буквы и цифры, без пробелов.", "danger")
                return render_template("register.html")
            if not email:
                flash("Укажите email.", "danger")
                return render_template("register.html")
            if len(password) < 6:
                flash("Пароль должен быть не менее 6 символов.", "danger")
                return render_template("register.html")
            if len(password) > 128:
                flash("Пароль слишком длинный.", "danger")
                return render_template("register.html")
            if password != confirm_password:
                flash("Пароли не совпадают.", "danger")
                return render_template("register.html")
            if not request.form.get("agree"):
                flash("Нужно принять условия регистрации.", "danger")
                return render_template("register.html")

            hashed_password = generate_password_hash(password)
            conn = connect()
            c = conn.cursor()
            c.execute(
                "SELECT id FROM users WHERE LOWER(username) = LOWER(?) LIMIT 1",
                (username,),
            )
            if c.fetchone():
                conn.close()
                flash("Такое имя пользователя уже занято.", "danger")
                return render_template("register.html")
            c.execute("SELECT id FROM users WHERE email = ? LIMIT 1", (email,))
            if c.fetchone():
                conn.close()
                flash("Аккаунт с таким email уже зарегистрирован.", "danger")
                return render_template("register.html")
            try:
                c.execute(
                    """
                    INSERT INTO users (username, email, password, birth_date, notifications, email_notifications, last_login)
                    VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                """,
                    (username, email, hashed_password, birth_date, notifications, email_notifications),
                )
                conn.commit()
                user_id = c.lastrowid
                c.execute("INSERT INTO user_settings (user_id) VALUES (?)", (user_id,))
                conn.commit()
                conn.close()
            except sqlite3.IntegrityError:
                conn.close()
                flash("Не удалось создать аккаунт: email или имя уже используются.", "danger")
                return render_template("register.html")

            session["user_id"] = user_id
            session["username"] = username
            session["email"] = email
            session.permanent = False
            flash("Регистрация прошла успешно! Добро пожаловать!", "success")
            return redirect(url_for("index"))
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        next_url = _safe_next(request.form.get("next")) or _safe_next(request.args.get("next"))
        if request.method == "POST":
            email = _normalize_email(request.form.get("email"))
            password = request.form.get("password") or ""
            remember = request.form.get("remember")

            if not email or not password:
                flash("Введите email и пароль.", "danger")
                return render_template("login.html", next_url=next_url or "")

            conn = connect()
            c = conn.cursor()
            c.execute("SELECT * FROM users WHERE email = ?", (email,))
            user = c.fetchone()
            if user and check_password_hash(user[3], password):
                c.execute("UPDATE users SET last_login = CURRENT_TIMESTAMP WHERE id = ?", (user[0],))
                conn.commit()
                conn.close()
                session["user_id"] = user[0]
                session["username"] = user[1]
                session["email"] = user[2]
                session.permanent = bool(remember)
                flash(f"С возвращением, {user[1]}!", "success")
                return redirect(next_url or url_for("index"))

            conn.close()
            flash("Неверный email или пароль.", "danger")
            return render_template("login.html", next_url=next_url or "")

        return render_template("login.html", next_url=next_url or "")

    @app.route("/logout")
    def logout():
        session.clear()
        flash("Вы вышли из аккаунта", "success")
        return redirect(url_for("index"))

    @app.route("/profile")
    def profile():
        if "user_id" not in session:
            flash("Пожалуйста, войдите в систему", "warning")
            return redirect(url_for("login", next=request.full_path))
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE id = ?", (session["user_id"],))
        user = c.fetchone()
        c.execute(
            """
            SELECT name, icon, earned_at FROM achievements WHERE user_id = ? ORDER BY earned_at DESC
        """,
            (session["user_id"],),
        )
        achievements = c.fetchall()
        conn.close()
        return render_template("profile.html", user=user, achievements=achievements)

    @app.route("/update_profile", methods=["POST"])
    def update_profile():
        if "user_id" not in session:
            flash("Пожалуйста, войдите в систему", "warning")
            return redirect(url_for("login", next=request.full_path))
        username = request.form["username"]
        email = request.form["email"]
        birth_date = request.form.get("birth_date")
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            UPDATE users
            SET username = ?, email = ?, birth_date = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """,
            (username, email, birth_date, session["user_id"]),
        )
        conn.commit()
        conn.close()
        session["username"] = username
        session["email"] = email
        flash("Профиль успешно обновлен!", "success")
        return redirect(url_for("profile"))

    @app.route("/update_notifications", methods=["POST"])
    def update_notifications():
        if "user_id" not in session:
            flash("Пожалуйста, войдите в систему", "warning")
            return redirect(url_for("login", next=request.full_path))
        notifications = 1 if request.form.get("news_notifications") else 0
        email_notifications = 1 if request.form.get("email_notifications") else 0
        conn = connect()
        c = conn.cursor()
        c.execute(
            """
            UPDATE users
            SET notifications = ?, email_notifications = ?
            WHERE id = ?
        """,
            (notifications, email_notifications, session["user_id"]),
        )
        conn.commit()
        conn.close()
        flash("Настройки уведомлений сохранены!", "success")
        return redirect(url_for("profile"))

    @app.route("/change_password", methods=["POST"])
    def change_password():
        if "user_id" not in session:
            flash("Пожалуйста, войдите в систему", "warning")
            return redirect(url_for("login", next=request.full_path))
        current = request.form["current_password"]
        new = request.form["new_password"]
        confirm = request.form["confirm_password"]
        if new != confirm:
            flash("Новые пароли не совпадают", "danger")
            return redirect(url_for("profile"))
        if len(new) < 6:
            flash("Пароль должен быть не менее 6 символов", "danger")
            return redirect(url_for("profile"))
        conn = connect()
        c = conn.cursor()
        c.execute("SELECT password FROM users WHERE id = ?", (session["user_id"],))
        user = c.fetchone()
        if not check_password_hash(user[0], current):
            flash("Неверный текущий пароль", "danger")
            conn.close()
            return redirect(url_for("profile"))
        hashed = generate_password_hash(new)
        c.execute("UPDATE users SET password = ? WHERE id = ?", (hashed, session["user_id"]))
        conn.commit()
        conn.close()
        flash("Пароль успешно изменен!", "success")
        return redirect(url_for("profile"))

    @app.errorhandler(404)
    def page_not_found(e):
        return (
            "<h1>404 Страница не найдена</h1>"
            "<p>Проверьте правильность введенного адреса</p>"
            "<a href='/'>Вернуться на главную</a>",
            404,
        )

    @app.errorhandler(500)
    def internal_server_error(e):
        return (
            "<h1>500 Внутренняя ошибка сервера</h1>"
            "<p>Что-то пошло не так. Попробуйте позже.</p>"
            "<a href='/'>Вернуться на главную</a>",
            500,
        )