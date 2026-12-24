from app.tasks.celery_app import celery_app


def test_english_queue_is_separate_from_default():
    router = celery_app.amqp.router
    for task in (
        "refresh_question_english_vocabulary",
        "grade_english_collocations",
        "refresh_english_rank_snapshot",
    ):
        assert router.route({}, f"app.tasks.{task}")["queue"].name == "english_nlp"
    assert router.route({}, "app.tasks.reconcile_import_jobs")["queue"].name == "celery"
