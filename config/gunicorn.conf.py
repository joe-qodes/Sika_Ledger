"""Gunicorn: the production web server that runs Django in the container (Bit 13).

`manage.py runserver` is for development only: single process, not hardened.
Gunicorn runs several worker PROCESSES, each with several THREADS, so a
slow request doesn't hold up everyone else.
"""

import os
import shutil

bind = "0.0.0.0:8000"
workers = int(os.environ.get("WEB_CONCURRENCY", "3"))
worker_class = "gthread"
threads = int(os.environ.get("WEB_THREADS", "4"))
timeout = 30  # a request taking longer than this is killed and its worker restarted
graceful_timeout = 20  # on shutdown, finish in-flight requests first
accesslog = None  # our middleware writes one structured line per request instead


def on_starting(server):
    # Each worker process writes its metrics to files here; /metrics adds them up.
    # Stale files from a previous run would be added up too, so start clean.
    directory = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if directory:
        shutil.rmtree(directory, ignore_errors=True)
        os.makedirs(directory, exist_ok=True)


def child_exit(server, worker):
    from prometheus_client import multiprocess

    multiprocess.mark_process_dead(worker.pid)
