import logging

from app.db import connect

logger = logging.getLogger(__name__)


def add_points(user_id, points, source, source_id=None):
    conn = connect()
    c = conn.cursor()
    c.execute("SELECT points FROM users WHERE id = ?", (user_id,))
    row = c.fetchone()
    if not row:
        conn.close()
        return 0
    current_points = row[0]
    new_total = current_points + points
    c.execute("UPDATE users SET points = ? WHERE id = ?", (new_total, user_id))
    c.execute(
        """
        INSERT INTO points_history (user_id, points_change, total_points, source, source_id)
        VALUES (?, ?, ?, ?, ?)
    """,
        (user_id, points, new_total, source, source_id),
    )
    conn.commit()
    conn.close()
    check_all_achievements(user_id)
    return new_total


def check_all_achievements(user_id):
    conn = connect()
    c = conn.cursor()
    c.execute(
        "SELECT points, correct_predictions, total_predictions FROM users WHERE id = ?",
        (user_id,),
    )
    user_stats = c.fetchone()
    if not user_stats:
        conn.close()
        return
    points, correct, total = user_stats
    achievements_to_check = []
    if total >= 1:
        achievements_to_check.append(("first_prediction", user_id))
    if total >= 5:
        achievements_to_check.append(("five_predictions", user_id))
    if total >= 10:
        achievements_to_check.append(("ten_predictions", user_id))
    if correct >= 1:
        achievements_to_check.append(("first_correct", user_id))
    if correct >= 5:
        achievements_to_check.append(("five_correct", user_id))
    if correct >= 10:
        achievements_to_check.append(("ten_correct", user_id))
    if points >= 100:
        achievements_to_check.append(("hundred_points", user_id))
    for achievement_key, uid in achievements_to_check:
        c.execute(
            "SELECT name, description, icon, points_bonus FROM achievements_list WHERE achievement_key = ?",
            (achievement_key,),
        )
        ach_data = c.fetchone()
        if ach_data:
            name, desc, icon, bonus = ach_data
            c.execute(
                "SELECT id FROM achievements WHERE user_id = ? AND achievement_key = ?",
                (uid, achievement_key),
            )
            if not c.fetchone():
                c.execute(
                    """
                    INSERT INTO achievements (user_id, achievement_key, name, description, icon, points_awarded)
                    VALUES (?, ?, ?, ?, ?, ?)
                """,
                    (uid, achievement_key, name, desc, icon, bonus),
                )
                if bonus > 0:
                    add_points(uid, bonus, "achievement", c.lastrowid)
    conn.commit()
    conn.close()


def get_top_users(limit=10):
    conn = connect()
    c = conn.cursor()
    c.execute(
        """
        SELECT username, points, correct_predictions, total_predictions
        FROM users
        WHERE points > 0 OR total_predictions > 0
        ORDER BY points DESC
        LIMIT ?
    """,
        (limit,),
    )
    users = c.fetchall()
    conn.close()
    result = []
    for user in users:
        pts = user[1]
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
        accuracy = 0.0
        if user[3] > 0:
            accuracy = round((user[2] / user[3]) * 100, 1)
        result.append(
            {
                "username": user[0],
                "points": user[1],
                "correct": user[2],
                "total": user[3],
                "rank": rank,
                "accuracy": accuracy,
            }
        )
    return result
