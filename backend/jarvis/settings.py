"""JARVIS backend settings.

All secrets come from backend/.env (never committed). See .env.example.
"""
import hashlib
import base64
import os
from datetime import timedelta
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


DEBUG = env_bool("DJANGO_DEBUG", True)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("DJANGO_SECRET_KEY must be set when DEBUG is off.")
    SECRET_KEY = "dev-only-insecure-key-change-me"

ALLOWED_HOSTS = [h.strip() for h in os.environ.get("DJANGO_ALLOWED_HOSTS", "*" if DEBUG else "").split(",") if h.strip()]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "core",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "jarvis.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "jarvis.wsgi.application"

# Database: DATABASE_URL > DB_PASSWORD (local PostgreSQL) > SQLite (dev fallback only)
if os.environ.get("DATABASE_URL"):
    DATABASES = {"default": dj_database_url.parse(os.environ["DATABASE_URL"], conn_max_age=60)}
elif os.environ.get("DB_PASSWORD"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ.get("DB_NAME", "jarvis"),
            "USER": os.environ.get("DB_USER", "postgres"),
            "PASSWORD": os.environ["DB_PASSWORD"],
            "HOST": os.environ.get("DB_HOST", "localhost"),
            "PORT": os.environ.get("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
        }
    }
else:
    DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "dev.sqlite3"}}

AUTH_USER_MODEL = "core.User"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

import sys  # noqa: E402

if "test" in sys.argv:
    PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # tests only

LANGUAGE_CODE = "en-in"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["core.sessions.SessionAuthentication"],  # the token AND its session (core/sessions.py)
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "EXCEPTION_HANDLER": "core.views.exception_handler",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.AnonRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {"user": "300/min", "anon": "30/min", "login": "10/min", "assistant": "40/min",
                                "ask": "12/min", "speak": "90/min"},
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=14),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
}

# Security headers
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True

# Production behind nginx + HTTPS (set on the VPS)
CSRF_TRUSTED_ORIGINS = [o.strip() for o in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o.strip()]
if env_bool("DJANGO_BEHIND_HTTPS_PROXY", False):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# ---------------------------------------------------------------- JARVIS
JARVIS_TIMEZONE = "Asia/Kolkata"

# Field-level encryption for MD private task content.
_fek = os.environ.get("FIELD_ENCRYPTION_KEY", "")
if not _fek:
    if not DEBUG:
        raise ImproperlyConfigured("FIELD_ENCRYPTION_KEY must be set when DEBUG is off.")
    # Dev fallback derived from SECRET_KEY so local runs work; production must set a real key.
    _fek = base64.urlsafe_b64encode(hashlib.sha256(("fek:" + SECRET_KEY).encode()).digest()).decode()
FIELD_ENCRYPTION_KEY = _fek

# AI brain. Keys stay on the server only. Two providers (27 Nov 2026): OpenAI's GPT through core/gpt.py, or Claude
# through the Anthropic SDK; JARVIS_AI_PROVIDER picks ("openai" whenever an OpenAI key is set, else "anthropic"),
# and every model below follows the provider unless its own env line pins it.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
JARVIS_AI_PROVIDER = os.environ.get("JARVIS_AI_PROVIDER", "openai" if OPENAI_API_KEY else "anthropic").lower()
# The local model (8 Dec 2026): JARVIS_AI_PROVIDER=ollama sends every brain call to Ollama on this server (core/ollama.py),
# one model for every job (the brain's own copy of Qwen3.5 4B, "jarvis-brain"), thinking off, no key, nothing leaves the
# box. Measured on the VPS: ~43 prompt tokens read a second, so the brain uses its compact prompt (JARVIS_AI_COMPACT, below).
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "jarvis-brain")
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "8192"))            # the window the model reads (the compact prompt is ~5k before the day's turns); its cache sits in the fenced memory
OLLAMA_KEEP_ALIVE = os.environ.get("OLLAMA_KEEP_ALIVE", "24h")             # the model stays in memory: no 6 s load before a reply
OLLAMA_TIMEOUT_SECONDS = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "300"))  # a cold turn reads the whole prompt (~3 min at 43 tokens/s); manage.py warm_brain reads it ahead
JARVIS_AI_KEY = OPENAI_API_KEY if JARVIS_AI_PROVIDER == "openai" else "local" if JARVIS_AI_PROVIDER == "ollama" else ANTHROPIC_API_KEY
JARVIS_AI_ENABLED = env_bool("JARVIS_AI_ENABLED", bool(JARVIS_AI_KEY))
# The compact brain (core/act.py): the short prompt, the slim tools, fewer open items, less evidence, a shorter window
# of the day. On by itself for the local model; JARVIS_AI_COMPACT=true tries it on GPT or Claude too.
JARVIS_AI_COMPACT = env_bool("JARVIS_AI_COMPACT", JARVIS_AI_PROVIDER == "ollama")
JARVIS_AI_EVIDENCE_CHARS = int(os.environ.get("JARVIS_AI_EVIDENCE_CHARS", "2500" if JARVIS_AI_COMPACT else "0"))  # 0 = evidence.MAX_CHARS
# A test run on a machine whose .env holds real keys must not ask the real models (money, and answers that change
# from run to run): the suites that want the real brain say so with JARVIS_REAL_BRAIN_TESTS=1 (core/tests_realbrain.py).
if len(sys.argv) > 1 and sys.argv[1] == "test" and os.environ.get("JARVIS_REAL_BRAIN_TESTS") != "1":
    JARVIS_AI_ENABLED = False
# The evidence fetched before the brain reads a sentence (core/evidence.py) runs its lookups in threads with a deadline;
# under the test runner they run in line (a test's rows live in one transaction other threads cannot see).
JARVIS_EVIDENCE_THREADS = env_bool("JARVIS_EVIDENCE_THREADS", not (len(sys.argv) > 1 and sys.argv[1] == "test"))
# The recipient's alert for work given on the team (its composed note takes the quick model two or three seconds) is
# written by a thread after the giver's transaction commits (core/services.py create_person_task), so the giver's
# answer never waits on it; in line under the test runner.
JARVIS_NOTE_THREADS = env_bool("JARVIS_NOTE_THREADS", not (len(sys.argv) > 1 and sys.argv[1] == "test"))


def _model(name: str, claude: str, gpt: str) -> str:
    if JARVIS_AI_PROVIDER == "ollama":
        return os.environ.get(name) or OLLAMA_MODEL  # one local model does every job
    return os.environ.get(name) or (gpt if JARVIS_AI_PROVIDER == "openai" else claude)


# The voice: OpenAI's realtime models (the live line and the spoken lines) or xAI's Grok. "openai" whenever an OpenAI
# key is set, else "xai"; JARVIS_VOICE_PROVIDER pins it.
JARVIS_VOICE_PROVIDER = os.environ.get("JARVIS_VOICE_PROVIDER", "openai" if OPENAI_API_KEY else "xai").lower()
OPENAI_VOICE_MODEL = os.environ.get("OPENAI_VOICE_MODEL", "gpt-realtime-2.1")        # the live line: ears and mouth
OPENAI_TTS_MODEL = os.environ.get("OPENAI_TTS_MODEL", "gpt-realtime-2.1")            # the spoken lines (text in, voice out): the full voice, not the mini (his ask, 30 Nov 2026)
OPENAI_TTS_VOICE = os.environ.get("OPENAI_TTS_VOICE", "cedar")                       # a male voice (the MD's choice in Settings maps onto one)
OPENAI_TRANSCRIBE_MODEL = os.environ.get("OPENAI_TRANSCRIBE_MODEL", "gpt-transcribe")  # what the line heard, for the screen
OPENAI_LIVE_VAD = os.environ.get("OPENAI_LIVE_VAD", "semantic_vad")        # when the speaker's turn ends: semantic_vad | server_vad
OPENAI_TRANSCRIBE_LANGUAGE = os.environ.get("OPENAI_TRANSCRIBE_LANGUAGE", "hi")  # the speaker's language for the transcript ("" = guessed)
# A WhatsApp text held for a moment is sent by the worker, and (3 Dec 2026) by a sender thread inside this server too,
# so it goes even where no worker runs; off in tests.
JARVIS_WHATSAPP_SENDER_THREAD = os.environ.get("JARVIS_WHATSAPP_SENDER_THREAD", "true").lower() == "true" and "test" not in sys.argv
OPENAI_SERVICE_TIER = os.environ.get("OPENAI_SERVICE_TIER", "")            # "fast" = OpenAI's Fast mode: up to 2.5x quicker, steadier brain calls at twice
                                                                           # the price (gpt-6.2-sol and -astra, 3 Dec 2026); "" = standard
OPENAI_LIVE_EAGERNESS = os.environ.get("OPENAI_LIVE_EAGERNESS", "low")  # semantic_vad: low | medium | high | auto; low waits for the whole thought (30 Nov 2026: pieces of one sentence confused the brain)
# GPT-Live-1.1 (30 Nov 2026): a full-duplex speech-to-speech line through JARVIS's own relay (core/live11.py, `manage.py
# live11_server`), which holds the OpenAI session (the key never reaches a phone), runs the brain when the model hands
# over and has it say the brain's exact line. JARVIS_LIVE_LINE picks the default line ("realtime" or "live11"); each
# person may choose in Settings. The relay's public address is what phones connect to (the laptop: adb reverse 8012).
# The default stays "realtime": a server with no relay running must never send phones to one (the laptop .env says live11).
JARVIS_LIVE_LINE = os.environ.get("JARVIS_LIVE_LINE", "realtime")
JARVIS_LIVE11_PORT = int(os.environ.get("JARVIS_LIVE11_PORT", "8012"))
JARVIS_LIVE11_URL = os.environ.get("JARVIS_LIVE11_URL", f"ws://localhost:{JARVIS_LIVE11_PORT}/live")
OPENAI_LIVE11_MODEL = os.environ.get("OPENAI_LIVE11_MODEL", "gpt-live-1.1")
# How the Live session hands work over (3 Dec 2026): "client" = every sentence to the phone and the full brain (as since
# 30 Nov); "responses" = OpenAI runs a small backend model inside the session with JARVIS's forms (work, meeting,
# reminder, WhatsApp, contact) and a hand_over form for the rest, so a clear order is done in 2–3 s without the brain.
JARVIS_LIVE11_DELEGATION = os.environ.get("JARVIS_LIVE11_DELEGATION", "client")
JARVIS_LIVE11_BACKEND_MODEL = os.environ.get("JARVIS_LIVE11_BACKEND_MODEL", "gpt-6.2-sol")
OPENAI_LIVE11_VOICE = os.environ.get("OPENAI_LIVE11_VOICE", "cedar")                   # a male voice (his rule); nira is the feminine Hindi one, marin the other
# The live line's daily limit per person, in minutes the line is open (11 Dec 2026: his cap is ₹200 a day; the minutes
# that buys are set here once the per-minute price is read off the OpenAI bill). Past it the phone's own listener
# answers for the rest of the day. 0 = no limit.
JARVIS_LIVE_DAILY_MINUTES = int(os.environ.get("JARVIS_LIVE_DAILY_MINUTES", "60"))
# His voice over JARVIS's for 0.7 s ("बस, सुनो") stops it; a backchannel ("हम्म") does not (core/live11.py barge).
JARVIS_LIVE_VOICE_BARGE = env_bool("JARVIS_LIVE_VOICE_BARGE", True)
# TaskPanel connector. "mock" = built-in contract double; "live" = the 3 Nov integration door; "gateway" = the real
# TaskPanel's api.php (contract v1, 23 Nov 2026, core/taskpanel/gateway.py), one token acting as the MD's account.
TASKPANEL_MODE = os.environ.get("TASKPANEL_MODE", os.environ.get("LARAVEL_MODE", "mock")).lower()
# The TaskPanel staff directory (Ramesh, Neha …) is shown and used only when this is on. Off until the real TaskPanel
# is connected (on by itself in gateway mode): the directory then holds only test people, and the team is everyone
# with a JARVIS account.
JARVIS_TASKPANEL_STAFF = env_bool("JARVIS_TASKPANEL_STAFF", TASKPANEL_MODE == "gateway")
# The language JARVIS speaks and writes to a person it knows nothing about yet ("hi" / "en"). Anyone can change their
# own in Settings; after that their own choice (or the language they speak) decides.
JARVIS_DEFAULT_LANGUAGE = os.environ.get("JARVIS_DEFAULT_LANGUAGE", "hi")
JARVIS_AI_COMMAND_MODEL = _model("JARVIS_AI_COMMAND_MODEL", "claude-haiku-5-5", "gpt-6.2-sol")
JARVIS_AI_BRIEFING_MODEL = _model("JARVIS_AI_BRIEFING_MODEL", "claude-sonnet-5-5", "gpt-6.2-sol")
JARVIS_AI_TIMEOUT_SECONDS = float(os.environ.get("JARVIS_AI_TIMEOUT_SECONDS", "20"))
# General questions ("aaj ka temperature?", "flight price?") use the everyday model with web search.
JARVIS_AI_ANSWER_MODEL = _model("JARVIS_AI_ANSWER_MODEL", "claude-sonnet-5-5", "gpt-6.2-sol")
# The answer path (core/ask.py, 24 Nov 2026): questions about the app's own data answered in one exact sentence by the
# strongest model with read-only lookups. Off = the fixed templates answer as before.
JARVIS_AI_ASK_ENABLED = env_bool("JARVIS_AI_ASK_ENABLED", True)
JARVIS_AI_ASK_MODEL = _model("JARVIS_AI_ASK_MODEL", "claude-opus-5-5", "gpt-6.2-astra")
JARVIS_AI_ASK_EFFORT = os.environ.get("JARVIS_AI_ASK_EFFORT", "medium")
# The act path (core/act.py, 25 Nov 2026): everything the speaker says, understood and done by the model with the day's
# thread in front of it and tools around the services; the everyday model reads first, the strong one when it is unsure
# (Sonnet → Opus). On GPT the strong model reads every turn itself (28 Nov 2026: measured ~0.5 s more per round than
# Sol, and his test found Sol's reading "too bad"); the handoff is skipped when both names are the same. Off = the fixed engine.
JARVIS_AI_ACT_ENABLED = env_bool("JARVIS_AI_ACT_ENABLED", bool(JARVIS_AI_KEY))
JARVIS_AI_ACT_MODEL = _model("JARVIS_AI_ACT_MODEL", "claude-sonnet-5-5", "gpt-6.2-astra")
# A plain question (nothing to change, nothing asked of him open) may be read by a cheaper everyday model first (1 Dec 2026:
# his ask, "Sol for read-only questions, Astra kept for actions"); unsure, it hands the turn to the strong model as before.
# The default stays the strong model: the bank run of 1 Dec gave Sol problems in 7 of the 8 groups it finished (Astra had
# passed all 14 on 29 Nov) before the credits ran out mid-run. JARVIS_AI_ACT_READ_MODEL=gpt-6.2-sol switches it on.
JARVIS_AI_ACT_READ_MODEL = _model("JARVIS_AI_ACT_READ_MODEL", "claude-sonnet-5-5", "gpt-6.2-astra")
# Sonnet for every job on Claude (10 Dec 2026, his word: "the Claude, the Sonnet model", efficiently): no hand-over to Opus,
# whose calls cost twice and share no cache with Sonnet's. JARVIS_AI_ACT_STRONG_MODEL=claude-opus-5-5 brings it back.
JARVIS_AI_ACT_STRONG_MODEL = _model("JARVIS_AI_ACT_STRONG_MODEL", "claude-sonnet-5-5", "gpt-6.2-astra")
JARVIS_AI_ACT_EFFORT = os.environ.get("JARVIS_AI_ACT_EFFORT", "low")  # 29 Nov 2026: low 4.05/4.12 s vs medium 4.51/4.76 s a round, same 6/6 twice over
# The lanes (core/lanes.py, 8 Dec 2026): the clock and the lookups, an order, a task-management shape, done by the server in
# a millisecond before any model reads the sentence. Off = every sentence goes to the brain as before. Under the test runner
# they are off by default (the engine's and the brain's own suites read their sentences themselves); tests_lanes switches them on.
JARVIS_LANES = env_bool("JARVIS_LANES", not (len(sys.argv) > 1 and sys.argv[1] == "test"))
# The reader (core/reader.py, 10 Dec 2026): for a sentence no lane takes, one short call to the LOCAL model for what is
# wanted and its words, done by the lanes; only with the local brain (JARVIS_AI_PROVIDER=ollama) and the lanes on.
JARVIS_READER = env_bool("JARVIS_READER", not (len(sys.argv) > 1 and sys.argv[1] == "test"))  # off in the suites, as the lanes (tests_reader turns it on)
# The reader's model on Claude (core/reader.py): the brain's own model by default (one cache, one bill);
# JARVIS_READER_MODEL=claude-haiku-5-5 makes the reading about 20x cheaper and faster, if its readings hold up.
JARVIS_READER_MODEL = os.environ.get("JARVIS_READER_MODEL", "") or JARVIS_AI_ACT_MODEL
# Offers (core/suggest.py, 12 Dec 2026, his ask): a work answer ends in one suggestion with a question a yes carries out
# ("आप कहें तो इसे आज 3 बजे के लिए शेड्यूल कर दूँ?"). JARVIS_OFFERS=0 turns them off (the suggestion lines stay, without
# the question). Off in the suites by default, as the lanes (their lines depend on the hour they run); tests_offers turns them on.
JARVIS_OFFERS = env_bool("JARVIS_OFFERS", not (len(sys.argv) > 1 and sys.argv[1] == "test"))
JARVIS_AI_ANSWER_TIMEOUT_SECONDS = float(os.environ.get("JARVIS_AI_ANSWER_TIMEOUT_SECONDS", "50"))
JARVIS_AI_MAX_SEARCHES = int(os.environ.get("JARVIS_AI_MAX_SEARCHES", "3"))  # web searches per question
JARVIS_AI_DAILY_ANSWER_LIMIT = int(os.environ.get("JARVIS_AI_DAILY_ANSWER_LIMIT", "150"))  # per user per day

# xAI (Grok): the next brain and voice. Key stays on the server only. Models can be pinned per job.
XAI_API_KEY = os.environ.get("XAI_API_KEY", "")
XAI_BASE_URL = os.environ.get("XAI_BASE_URL", "https://api.x.ai/v1").rstrip("/")
XAI_COMMAND_MODEL = os.environ.get("XAI_COMMAND_MODEL", "grok-4.3")      # fast: commands, agent tools
XAI_SMART_MODEL = os.environ.get("XAI_SMART_MODEL", "grok-4.7")          # briefings, hard questions, web search
XAI_VOICE_MODEL = os.environ.get("XAI_VOICE_MODEL", "grok-voice-3.0")    # speech-to-speech
XAI_STT_MODEL = os.environ.get("XAI_STT_MODEL", "grok-voice-transcribe-2.0")
XAI_TTS_VOICE = os.environ.get("XAI_TTS_VOICE", "naksh")  # a male voice (the MD's choice in Settings wins)
XAI_TIMEOUT_SECONDS = float(os.environ.get("XAI_TIMEOUT_SECONDS", "40"))
# JARVIS's spoken replies are voiced by Grok. A per-person daily character cap keeps the bill predictable
# (60,000 characters is roughly 500 short replies, under one dollar); past it the phone uses its own voice.
JARVIS_GROK_VOICE = env_bool("JARVIS_GROK_VOICE", True)
# The live voice line (core/livevoice.py): Grok's realtime model as ears, mouth and form-filler; the server stays the
# brain. Off = the phones use the usual turn-by-turn way. XAI_LIVE_REASONING: "none" for the quickest replies, "high"
# (the model's default) for the most careful form, "" = the model's default.
JARVIS_LIVE_VOICE = env_bool("JARVIS_LIVE_VOICE", True)
XAI_LIVE_REASONING = os.environ.get("XAI_LIVE_REASONING", "")
# Photos, documents and voice notes on tasks (core/filestore.py): kept on disk here, every byte encrypted with the
# field key, so the folder is as unreadable as the database. Outside the repository by default.
JARVIS_FILES_DIR = os.environ.get("JARVIS_FILES_DIR", str(BASE_DIR.parent / "files-store"))
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024 * 1024
JARVIS_TTS_DAILY_CHAR_LIMIT = int(os.environ.get("JARVIS_TTS_DAILY_CHAR_LIMIT", "60000"))
JARVIS_TTS_MAX_CHARS = int(os.environ.get("JARVIS_TTS_MAX_CHARS", "700"))  # one spoken reply, cut at a sentence end

# App updates over the air (the Expo Updates protocol, served by JARVIS itself; see core/appupdates.py).
# The store holds the published app code; the private key signs every update (phones accept only signed ones) and
# never leaves this server. JARVIS_PUBLIC_URL is how phones reach this server (nginx may hide the port from Django).
JARVIS_UPDATES_DIR = Path(os.environ.get("JARVIS_UPDATES_DIR", str(BASE_DIR.parent / "updates-store")))
JARVIS_UPDATES_KEY_FILE = Path(os.environ.get("JARVIS_UPDATES_KEY_FILE", str(BASE_DIR.parent / "keys" / "updates-private.pem")))
JARVIS_PUBLIC_URL = os.environ.get("JARVIS_PUBLIC_URL", "").rstrip("/")

# Walkie-talkie: the live-connection relay (manage.py walkie_server) and where phones reach it. On the laptop
# ws://localhost:8001/ws/walkie/ (the relay's own port, through adb reverse); live: nginx passes /ws/ to the relay.
JARVIS_WALKIE_PORT = int(os.environ.get("JARVIS_WALKIE_PORT", "8001"))
JARVIS_WALKIE_URL = os.environ.get("JARVIS_WALKIE_URL", "").rstrip("/")

# Live push to the phones (Firebase Cloud Messaging). Either a path to the service-account key or its JSON.
# Without one, push is off and the phones fall back to their half-minute check.
FIREBASE_SERVICE_ACCOUNT_FILE = os.environ.get("FIREBASE_SERVICE_ACCOUNT_FILE", "")
FIREBASE_SERVICE_ACCOUNT_JSON = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON", "")
JARVIS_PUSH_ENABLED = env_bool("JARVIS_PUSH_ENABLED", True)
# Sign in by username + password (the old screen, the console). Phones sign in by phone number (an SMS code through
# Firebase, Nov 2026); set this to false once every phone runs the phone sign-in, and only the OTP remains.
JARVIS_PASSWORD_LOGIN = env_bool("JARVIS_PASSWORD_LOGIN", True)

# TaskPanel connector (TASKPANEL_MODE above). live: the signed integration door; gateway: api.php with a token and
# the shared signing secret (TASKPANEL_BASE_URL = https://host/taskPanel/api.php). Writes stay off until switched on
# here AND on the TaskPanel side. TASKPANEL_HIDE_KEYS: TaskPanel logins that are not people (test and company logins),
# never shown and never given work. TASKPANEL_EXPECTED_ACTOR: the TaskPanel account the token acts as (the MD's).
TASKPANEL_BASE_URL = os.environ.get("TASKPANEL_BASE_URL", "").rstrip("/")
TASKPANEL_KEY_ID = os.environ.get("TASKPANEL_KEY_ID", "")
TASKPANEL_SIGNING_SECRET = os.environ.get("TASKPANEL_SIGNING_SECRET", "")
TASKPANEL_API_TOKEN = os.environ.get("TASKPANEL_API_TOKEN", "")
TASKPANEL_API_SECRET = os.environ.get("TASKPANEL_API_SECRET", TASKPANEL_SIGNING_SECRET)
TASKPANEL_EXPECTED_ACTOR = os.environ.get("TASKPANEL_EXPECTED_ACTOR", "")
TASKPANEL_HIDE_KEYS = [k.strip() for k in os.environ.get("TASKPANEL_HIDE_KEYS", "").split(",") if k.strip()]
TASKPANEL_ENV = os.environ.get("TASKPANEL_ENV", "local")
TASKPANEL_EXPECTED_INSTANCE = os.environ.get("TASKPANEL_EXPECTED_INSTANCE", "")
TASKPANEL_VERIFY_TLS = env_bool("TASKPANEL_VERIFY_TLS", True)
TASKPANEL_WRITES_ENABLED = env_bool("TASKPANEL_WRITES_ENABLED", TASKPANEL_MODE not in ("live", "gateway"))
TASKPANEL_DEFAULT_CATEGORY = os.environ.get("TASKPANEL_DEFAULT_CATEGORY", "other" if TASKPANEL_MODE == "gateway" else "general")
TASKPANEL_CONNECT_TIMEOUT = float(os.environ.get("TASKPANEL_CONNECT_TIMEOUT", "3"))
TASKPANEL_READ_TIMEOUT = float(os.environ.get("TASKPANEL_READ_TIMEOUT", "15"))
TASKPANEL_POLL_ACTIVE_SECONDS = int(os.environ.get("TASKPANEL_POLL_ACTIVE_SECONDS", "5"))
TASKPANEL_POLL_IDLE_SECONDS = int(os.environ.get("TASKPANEL_POLL_IDLE_SECONDS", "30"))
TASKPANEL_DIRECTORY_TTL_SECONDS = int(os.environ.get("TASKPANEL_DIRECTORY_TTL_SECONDS", "60"))
TASKPANEL_MOCK_PROGRESS = env_bool("TASKPANEL_MOCK_PROGRESS", True)

# WhatsApp texts (core/whatsapp.py, 28 Nov 2026) through the watipro.in API: "Nikki ko WhatsApp karo ki kal 10 baje
# aa jaye". Off unless the instance id and the token are both set (the brain is not even offered the tool);
# JARVIS_WHATSAPP_ENABLED=false switches it off while keeping them. The token never leaves this server.
WATIPRO_BASE_URL = (os.environ.get("WATIPRO_BASE_URL") or "https://biz.watipro.in/api").rstrip("/")
WATIPRO_INSTANCE_ID = os.environ.get("WATIPRO_INSTANCE_ID", "")
WATIPRO_ACCESS_TOKEN = os.environ.get("WATIPRO_ACCESS_TOKEN", "")
WATIPRO_TIMEOUT_SECONDS = float(os.environ.get("WATIPRO_TIMEOUT_SECONDS") or "20")
JARVIS_WHATSAPP_ENABLED = env_bool("JARVIS_WHATSAPP_ENABLED", bool(WATIPRO_INSTANCE_ID and WATIPRO_ACCESS_TOKEN))

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "loggers": {
        "jarvis": {"handlers": ["console"], "level": "INFO"},
        "django.request": {"handlers": ["console"], "level": "WARNING"},
    },
}
