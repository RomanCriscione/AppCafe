from pathlib import Path
from decouple import config
import dj_database_url
import sys

# ======================================================
# BASE
# ======================================================
BASE_DIR = Path(__file__).resolve().parent.parent

# ======================================================
# SECURITY
# ======================================================
SECRET_KEY = config("SECRET_KEY", default="django-insecure-dev-key")
DEBUG = config("DEBUG", default=True, cast=bool)

ALLOWED_HOSTS = [
    "localhost",
    "127.0.0.1",
    "gogota.ar",
    "www.gogota.ar",
]

# ======================================================
# APPLICATIONS
# ======================================================
INSTALLED_APPS = [
    # Django
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",
    "django.contrib.sitemaps",
    "widget_tweaks",

    # Apps propias (ANTES que allauth)
    "accounts",
    "core",
    "reviews",
    "surveys",
    "notifications",

    # Third party
    "rest_framework",
    "rest_framework.authtoken",
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",

    "cloudinary",
    "cloudinary_storage",

    "import_export",

    

]

SITE_ID = 1

# ======================================================
# MIDDLEWARE
# ======================================================
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",

    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",

    "allauth.account.middleware.AccountMiddleware",

    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# ======================================================
# URLS / WSGI
# ======================================================
ROOT_URLCONF = "cafe_reviews.urls"
WSGI_APPLICATION = "cafe_reviews.wsgi.application"

# ======================================================
# TEMPLATES
# ======================================================
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ======================================================
# DATABASE
# ======================================================
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}"
    )
}

# ======================================================
# AUTH / ALLAUTH
# ======================================================
AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
    "allauth.account.auth_backends.AuthenticationBackend",
]

AUTH_USER_MODEL = "accounts.CustomUser"

LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

ACCOUNT_AUTHENTICATION_METHOD = "email"
ACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_USERNAME_REQUIRED = False
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_FORMS = {"signup": "accounts.forms.CustomSignupForm"}

# La memoria por defecto guarda solo 300 datos: no alcanza para los límites
# de intentos ni para no contar dos veces la misma visita.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "OPTIONS": {"MAX_ENTRIES": 20000},
    }
}
GOOGLE_MOBILE_CLIENT_ID = config(
    "GOOGLE_MOBILE_CLIENT_ID",
    default="",
)

APPLE_MOBILE_CLIENT_ID = config(
    "APPLE_MOBILE_CLIENT_ID",
    default="ar.gogota.app",
)

APPLE_TEAM_ID = config(
    "APPLE_TEAM_ID",
    default="",
)

APPLE_KEY_ID = config(
    "APPLE_KEY_ID",
    default="",
)

APPLE_PRIVATE_KEY = config(
    "APPLE_PRIVATE_KEY",
    default="",
)

# ======================================================
# EMAIL (GMAIL)
# ======================================================
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"

EMAIL_HOST = "smtp.gmail.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True
SURVEYS_ADMIN_DAILY_LIMIT = config("SURVEYS_ADMIN_DAILY_LIMIT", default=0, cast=int)

EMAIL_HOST_USER = config("EMAIL_HOST_USER", default="")
EMAIL_HOST_PASSWORD = config("EMAIL_HOST_PASSWORD", default="")

DEFAULT_FROM_EMAIL = "Gota <no_reply@gogota.ar>"



# ======================================================
# PASSWORD VALIDATION
# ======================================================
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ======================================================
# I18N
# ======================================================
LANGUAGE_CODE = "es-ar"
TIME_ZONE = "America/Argentina/Buenos_Aires"
USE_I18N = True
USE_TZ = True

# ======================================================
# NOTIFICACIONES AL CELULAR
# ======================================================
# Clave de Firebase (el JSON completo). Se carga en Render, nunca en el código.
FIREBASE_CREDENTIALS = config("FIREBASE_CREDENTIALS", default="").strip()
NOTIFICATIONS_IN_BACKGROUND = config(
    "NOTIFICATIONS_IN_BACKGROUND", default=True, cast=bool,
)

# ======================================================
# LINKS QUE ABREN LA APP
# ======================================================
# Huellas públicas de las firmas de la app en Android. La primera es la de
# subida; la de Google Play se agrega en Render, separada por comas.
ANDROID_APP_FINGERPRINTS = [
    "C8:2A:61:B5:49:CB:6C:CE:44:66:55:3D:BF:3E:0F:A2:"
    "40:35:D1:7E:A0:BC:20:98:BD:FA:FA:BB:26:A3:DC:B7",
] + [
    value.strip().upper()
    for value in config("ANDROID_PLAY_FINGERPRINT", default="").split(",")
    if value.strip()
]

# ======================================================
# STATIC / MEDIA
# ======================================================
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [
    BASE_DIR / "static",
]

MEDIA_URL = ""
# MEDIA_ROOT = BASE_DIR / "media"

# ======================================================
# DEFAULTS
# ======================================================
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ======================================================
# DJANGO REST FRAMEWORK
# ======================================================
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.TokenAuthentication",
        "rest_framework.authentication.SessionAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",
    ],
}

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "ERROR",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": True,
        },
    },
}

# ======================================================
# CLOUDINARY (IMÁGENES)
# ======================================================
import cloudinary
import cloudinary.uploader
import cloudinary.api
import os

CLOUDINARY_STORAGE = {
    "CLOUD_NAME": os.environ.get("CLOUDINARY_CLOUD_NAME"),
    "API_KEY": os.environ.get("CLOUDINARY_API_KEY"),
    "API_SECRET": os.environ.get("CLOUDINARY_API_SECRET"),
}

# STORAGE CONFIG (DJANGO 4+)
# STORAGE CONFIG (DJANGO 4+)
if "test" in sys.argv:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
else:
    STORAGES = {
        "default": {
            "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage",
        },
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
        },
    }


