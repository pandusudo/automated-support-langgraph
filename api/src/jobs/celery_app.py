"""Shared Celery publisher and worker configuration."""

from celery import Celery

from config.settings import settings

QUEUE = "inbound_email"
TASK = "jobs.process_email"


def create_celery_app() -> Celery:
    app = Celery(
        "support_ticket_automation",
        broker=settings.celery_broker_url.get_secret_value(),
    )
    app.conf.update(
        worker_concurrency=settings.celery_worker_concurrency,
        task_serializer="json",
        accept_content=["json"],
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_soft_time_limit=540,
        task_time_limit=600,
        worker_cancel_long_running_tasks_on_connection_loss=True,
        worker_prefetch_multiplier=1,
        result_backend=None,
        task_default_queue=QUEUE,
        task_publish_retry=False,
        broker_connection_timeout=5,
        broker_transport_options={
            "socket_connect_timeout": 5,
            "socket_timeout": 5,
            "visibility_timeout": 900,
        },
    )

    return app
