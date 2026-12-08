import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or "dev-only-insecure-key"
DEBUG = os.environ.get("DJANGO_DEBUG", "1") == "1"

# 箱唛/发票页用同源 iframe 内嵌 PDF;DENY 会让浏览器显示灰色占位图标
X_FRAME_OPTIONS = "SAMEORIGIN"
ALLOWED_HOSTS = [h for h in
                 os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h] \
    or ["localhost", "127.0.0.1"]

# 对外 Web 面加固(DEBUG=0 时生效;本地开发不受影响)
if not DEBUG and SECRET_KEY == "dev-only-insecure-key":
    from django.core.exceptions import ImproperlyConfigured
    raise ImproperlyConfigured("DJANGO_DEBUG=0 时必须设置 DJANGO_SECRET_KEY")
CSRF_TRUSTED_ORIGINS = [o for o in os.environ.get(
    "DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]
if not DEBUG:
    # 反代(nginx)必须传 X-Forwarded-Proto,否则 SSL 跳转会循环
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # 纯内网 HTTP 部署时设 DJANGO_COOKIE_SECURE=0,否则登录态写不进去
    _COOKIE_SECURE = os.environ.get("DJANGO_COOKIE_SECURE", "1") == "1"
    SESSION_COOKIE_SECURE = _COOKIE_SECURE
    CSRF_COOKIE_SECURE = _COOKIE_SECURE
    SECURE_HSTS_SECONDS = int(os.environ.get("DJANGO_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    # 纯内网 HTTP 部署时设 DJANGO_SSL_REDIRECT=0
    SECURE_SSL_REDIRECT = os.environ.get("DJANGO_SSL_REDIRECT", "1") == "1"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "jiansu_logistics.audit",
    "jiansu_logistics.carriers",
    "jiansu_logistics.quotes",
    "jiansu_logistics.lingxing",
    "jiansu_logistics.forwarders",
    "jiansu_logistics.products",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "jiansu_logistics.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "jiansu_logistics.context_processors.roles",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "jiansu_logistics.wsgi.application"


def _db_config() -> dict:
    url = os.environ.get("DATABASE_URL")
    if url:
        p = urlparse(url)
        return {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": p.path.lstrip("/"),
            "USER": p.username,
            "PASSWORD": p.password,
            "HOST": p.hostname or "",
            "PORT": p.port or "",
        }
    db_path = BASE_DIR / "data" / "db.sqlite3"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return {"ENGINE": "django.db.backends.sqlite3", "NAME": db_path}


DATABASES = {"default": _db_config()}

# SQLite 并发加固:WAL 允许读写并行,busy_timeout 防锁冲突直接报错
from django.db.backends.signals import connection_created


def _sqlite_pragmas(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        with connection.cursor() as cur:
            cur.execute("PRAGMA busy_timeout=20000")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")


connection_created.connect(_sqlite_pragmas)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
