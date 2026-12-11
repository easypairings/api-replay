from os import environ as env

from .utils import DOES_NOT_EXIST

API_REPLAY_RETRIES = int(env.get("API_REPLAY_RETRIES", "10"))
API_REPLAY_BASE = int(env.get("API_REPLAY_BASE", "2"))
API_REPLAY_TIMEOUT = float(env.get("API_REPLAY_TIMEOUT", "30"))
# Seconds to keep a stored request; 0 keeps it until its source is deleted
API_REPLAY_REQUEST_TTL = int(env.get("API_REPLAY_REQUEST_TTL", "0"))
DEBUG = env.get("DEBUG", "false").lower() in {"1", "true", "yes", "on"}
REDIS_URL = env.get("REDIS_URL", DOES_NOT_EXIST)
RQ_DEFAULT_URL = env.get("RQ_DEFAULT_URL", DOES_NOT_EXIST)
SECRET_KEY = env.get("SECRET_KEY", DOES_NOT_EXIST)
