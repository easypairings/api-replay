"""WSGI entry point for servers such as gunicorn: ``gunicorn api_replay.wsgi:app``."""

from .core import setup_app

app = setup_app()
