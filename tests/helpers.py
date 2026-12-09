"""Helpers shared by several test files."""

import threading

from django.db import connection


def run_concurrently(jobs):
    """Start every job at the same instant, in its own thread and database connection.

    Returns one item per job, in order: the job's return value, or the
    exception it raised. A threading.Barrier holds every thread at the
    starting line, then releases them together.
    """
    barrier = threading.Barrier(len(jobs))
    results = [None] * len(jobs)

    def worker(index, job):
        try:
            barrier.wait()
            results[index] = job()
        except Exception as error:
            results[index] = error
        finally:
            connection.close()  # each thread opened its own connection; release it

    threads = [threading.Thread(target=worker, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results
