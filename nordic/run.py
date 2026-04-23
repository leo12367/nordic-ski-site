from app import create_app
from app.services.calendar import parse_and_update_games, update_events_status
from app.services.external import auto_update_all
from app.services.scheduler import init_scheduler

app = create_app()


def main():
    init_scheduler()
    try:
        parse_and_update_games()
        update_events_status()
        auto_update_all()
    except Exception as e:
        app.logger.warning("Стартовое обновление данных пропущено: %s", e)

    print("=" * 60)
    print("Сервер: http://127.0.0.1:5010/")
    print("=" * 60)
    app.run(debug=True, port=5000, use_reloader=False)


if __name__ == "__main__":
    main()
