from app.tasks.celery_app import build_beat_schedule, celery_app
from app.tasks.english_vocabulary_tasks import dispatch_question_english_vocabulary_refresh


def test_english_queue_is_separate_from_default():
    router = celery_app.amqp.router
    for task in (
        "refresh_question_english_vocabulary",
        "reconcile_english_vocabulary",
        "refresh_english_rank_snapshot",
    ):
        assert router.route({}, f"app.tasks.{task}")["queue"].name == "english_nlp"
    for task in ("grade_english_collocations", "reconcile_english_collocation_grading", "reconcile_import_jobs"):
        assert router.route({}, f"app.tasks.{task}")["queue"].name == "celery"
    assert dispatch_question_english_vocabulary_refresh.acks_late


def test_english_beat_tasks_expire_before_next_tick():
    schedule = build_beat_schedule()
    for name, interval, expires in (
        ("reconcile-english-vocabulary", 60, 55),
        ("reconcile-english-collocation-grading", 60, 55),
        ("refresh-english-rank-snapshot", 300, 290),
    ):
        assert schedule[name] == {
            "task": "app.tasks." + name.replace("-", "_"),
            "schedule": interval,
            "options": {"expires": expires},
        }
