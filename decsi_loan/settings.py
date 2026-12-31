# loan_system/settings.py

import os
import sys
from pathlib import Path
import environ
import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv
from datetime import timedelta

from decsi_loan.production_checks import is_manage_py_test, production_setting_errors

# Load environment variables from .env file
load_dotenv()

# Build paths inside the project like this: BASE_DIR / 'subdir'.
BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv('SECRET_KEY', 'default_secret_key')


def _env_bool(name, default=False):
    """Parse a truthy/falsey environment flag. Missing/blank uses *default*."""
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == '':
        return bool(default)
    return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')


DEBUG = _env_bool('DEBUG', default=False)


def _https_allow_any_host():
    """Field HTTPS overlay: accept whatever LAN IP DHCP assigned (not a baked Host)."""
    if os.getenv('USE_HTTPS_PROXY', '') != '1':
        return False
    return os.getenv('HTTPS_ALLOW_ANY_HOST', '1').strip().lower() in (
        '1',
        'true',
        'yes',
        'on',
    )


_allowed = os.getenv('ALLOWED_HOSTS', '*').strip()
ALLOWED_HOSTS = [h.strip() for h in _allowed.split(',') if h.strip()] if _allowed else ['*']
if _https_allow_any_host():
    ALLOWED_HOSTS = ['*']
# Accept any private-network IP as the Host (phones/tablets on the same Wi-Fi,
# DHCP-assigned addresses). Default on for development, off in production
# unless set. See loans/lan_hosts.py.
ALLOW_PRIVATE_NETWORK_HOSTS = _env_bool('ALLOW_PRIVATE_NETWORK_HOSTS', default=DEBUG)

# Application definition

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    'loans',
    'collateral',
    'partners',  # market price tables only (feature removed); kept for migration history
    'applicant_portal',
    'group_lending',
    'branch_queue',
    'frontlink',
    'fieldapi',
]

MIDDLEWARE = [
    # First: approves private-network IP hosts before anything reads the host
    'loans.lan_hosts.PrivateNetworkHostMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    # Front/core split: each server only serves its own pages (frontlink/middleware.py)
    'frontlink.middleware.RoleGateMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # Who made the request, for the loan stage history written from model signals
    'loans.current_user.CurrentUserMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    # Tigrinya / English on customer pages only; the staff hub stays English
    'applicant_portal.language.CustomerLanguageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
    # On-prem product license (Ed25519); blocks app when missing/expired past grace
    'loans.license_middleware.LicenseEnforcementMiddleware',
    # After apps URLs: bare staff paths (/manage_users/ …) → /hub/…
    'loans.legacy_hub_redirect.StaffHubLegacyRedirectMiddleware',
    'loans.middleware.DelegationPrincipalLockoutMiddleware',
    # Optional staff sign-in hours (Settings → Sign-in hours; off by default)
    'loans.middleware.StaffAccessHoursMiddleware',
    'loans.middleware.EnforceMfaMiddleware',
    'loans.middleware.IdleSessionMiddleware',
]

# --- On-prem license (Seqela-signed; see docs/deployment/) ---
LICENSE_KEY = os.getenv('LICENSE_KEY', '').strip()
LICENSE_KEY_FILE = os.getenv('LICENSE_KEY_FILE', '').strip()
LICENSE_GRACE_DAYS = int(os.getenv('LICENSE_GRACE_DAYS', '7') or 7)
# LICENSE_ENFORCE: unset = enforce when DEBUG=False; set true/false to override
LICENSE_ENFORCE = os.getenv('LICENSE_ENFORCE', '').strip()
if is_manage_py_test(sys.argv):
    # Expired/missing keys must not 403 the whole suite. Opt in with override_settings.
    LICENSE_ENFORCE = 'false'

ROOT_URLCONF = 'decsi_loan.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / "templates"],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'loans.context_processors.loan_notifications',
                'loans.context_processors.staff_delegations',
                'loans.context_processors.agent_assistant',
                'loans.context_processors.staff_nav',
                'loans.context_processors.product_license',
                'collateral.context_processors.gebeta_maps',
                'collateral.context_processors.collateral_access',
                'collateral.context_processors.field_https',
                'applicant_portal.context_processors.portal_notices',
            ],
        },
    },
]

WSGI_APPLICATION = 'decsi_loan.wsgi.application'

# Custom User Model
AUTH_USER_MODEL = 'loans.CustomUser'

# Database
# https://docs.djangoproject.com/en/2.2/ref/settings/#databases

# Database configuration for PostgreSQL
DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': os.getenv('DB_NAME', 'decsiloandb'),
        'USER': os.getenv('DB_USER', 'decsiloandbuser'),
        'PASSWORD': os.getenv('DB_PASSWORD', 'decsiloandbpassword'),
        'HOST': os.getenv('DB_HOST', 'db'),
        'PORT': os.getenv('DB_PORT', '5432'),
    }
}
if is_manage_py_test(sys.argv):
    # Second test database: the front-link tests run the external front and the core
    # side by side, each with its own rows (frontlink/testing.py).
    DATABASES['front'] = {
        **DATABASES['default'],
        'TEST': {'NAME': 'test_front_' + str(DATABASES['default']['NAME'])},
    }
    DATABASE_ROUTERS = ['frontlink.testing.SideRouter']

# --- Front / core split (frontlink/) -----------------------------------------------
# all   = one server for the Hub and Digital Apply (default)
# core  = the Hub in the DECSI data centre; Digital Apply runs on the external front
# front = the external server (Digital Apply only). The core opens every connection.
CREDITNEXA_ROLE = (os.getenv('CREDITNEXA_ROLE', 'all') or 'all').strip().lower()
FRONTLINK_SECRET = os.getenv('FRONTLINK_SECRET', '').strip()
FRONTLINK_KEY_ID = os.getenv('FRONTLINK_KEY_ID', 'core').strip() or 'core'
# Core: the front's address for the link, and where applicants are sent.
FRONTLINK_URL = os.getenv('FRONTLINK_URL', '').strip()
FRONTLINK_PUBLIC_URL = os.getenv('FRONTLINK_PUBLIC_URL', '').strip() or FRONTLINK_URL
FRONTLINK_VERIFY_TLS = os.getenv('FRONTLINK_VERIFY_TLS', 'true').strip()
# Front: DECSI's outgoing address(es) allowed to call the link (comma list, CIDR ok).
FRONTLINK_ALLOWED_IPS = os.getenv('FRONTLINK_ALLOWED_IPS', '').strip()
FRONTLINK_MAX_SKEW = int(os.getenv('FRONTLINK_MAX_SKEW', '300') or '300')
FRONTLINK_LOOKUP_WAIT = float(os.getenv('FRONTLINK_LOOKUP_WAIT', '12') or '12')
FRONTLINK_DRAFT_RETENTION_DAYS = int(os.getenv('FRONTLINK_DRAFT_RETENTION_DAYS', '90') or '90')

# Field API (collateral capture from phones; served by the front, or by this server when role=all)
FIELD_DEVICE_DAYS = int(os.getenv('FIELD_DEVICE_DAYS', '90') or '90')
FIELD_GPS_REVIEW_M = float(os.getenv('FIELD_GPS_REVIEW_M', '30') or '30')
FIELD_PHOTO_MAX_MB = int(os.getenv('FIELD_PHOTO_MAX_MB', '15') or '15')
FIELD_APP_DIR = os.getenv('FIELD_APP_DIR', str(BASE_DIR / 'field_app_dist'))
FIELD_CAPTURE_RETENTION_DAYS = int(os.getenv('FIELD_CAPTURE_RETENTION_DAYS', '30') or '30')

# Password validation
# https://docs.djangoproject.com/en/3.2/ref/settings/#auth-password-validators

PASSWORD_MIN_LENGTH = int(os.getenv('PASSWORD_MIN_LENGTH', '10') or '10')

AUTH_PASSWORD_VALIDATORS = [
    {
        'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator',
        'OPTIONS': {'min_length': PASSWORD_MIN_LENGTH},
    },
    {
        'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator',
    },
    {
        'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator',
    },
]

# Browser hardening (always on; not gated on DEBUG)
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
# JS clients must read csrftoken for AJAX
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = 'Lax'
# Plain-language page when a form carries an expired token.
CSRF_FAILURE_VIEW = 'decsi_loan.csrf_views.csrf_failure'



# Internationalization
# https://docs.djangoproject.com/en/3.2/topics/i18n/

LANGUAGE_CODE = 'en-us'

# Customer-facing pages (Digital Apply, the consultation queue) are in Tigrinya by default,
# with English one tap away. The staff hub stays in English. See applicant_portal.language.
LANGUAGES = [
    ('ti', 'ትግርኛ'),
    ('en', 'English'),
]
CUSTOMER_DEFAULT_LANGUAGE = os.getenv('CUSTOMER_DEFAULT_LANGUAGE', 'ti').strip() or 'ti'
LOCALE_PATHS = [BASE_DIR / 'locale']
LANGUAGE_COOKIE_NAME = 'decsi_lang'
LANGUAGE_COOKIE_AGE = 60 * 60 * 24 * 365
LANGUAGE_COOKIE_SAMESITE = 'Lax'

# Django has no built-in entry for Tigrinya.
import django.conf.locale  # noqa: E402

django.conf.locale.LANG_INFO.setdefault('ti', {
    'bidi': False, 'code': 'ti', 'name': 'Tigrinya', 'name_local': 'ትግርኛ',
})

TIME_ZONE = os.getenv('TIME_ZONE', 'Africa/Addis_Ababa').strip() or 'Africa/Addis_Ababa'

USE_I18N = True

# Localised formatting is always on since Django 4.0 (USE_L10N was removed in 5.0).

USE_TZ = True

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.2/howto/static-files/

STATIC_URL = '/static/'
# Only static/ is published. presentation/ holds sales proposals and demo
# recordings that must never be served from /static/.
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / 'staticfiles'
STORAGES = {
    'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedStaticFilesStorage'},
}
WHITENOISE_USE_FINDERS = DEBUG

# Media files (collateral building images)
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'

# settings.py

# STATIC_URL = '/static/'

# # Add this if you don't already have it
# STATICFILES_DIRS = [
#     os.path.join(BASE_DIR, "static"),
# ]

# Default primary key field type
# https://docs.djangoproject.com/en/3.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


LOGIN_URL = '/hub/login/'
LOGIN_REDIRECT_URL = '/hub/'
LOGOUT_REDIRECT_URL = '/hub/login/'

# Auth hardening (read from .env — see .env.example)
LOGIN_MAX_FAILED_ATTEMPTS = int(os.getenv('LOGIN_MAX_FAILED_ATTEMPTS', '5') or '5')
LOGIN_LOCKOUT_MINUTES = int(os.getenv('LOGIN_LOCKOUT_MINUTES', '15') or '15')
MFA_REQUIRED = os.getenv('MFA_REQUIRED', 'False').strip().lower() in ('1', 'true', 'yes', 'on')
# Roles that must use an authenticator app even when MFA_REQUIRED is off.
# Comma-separated role keys; blank to turn off. Add management roles as staff enrol.
# The test suite signs in as admins with no authenticator, so it defaults to none;
# tests for this rule switch it on with override_settings.
MFA_REQUIRED_ROLES = [
    r.strip()
    for r in os.getenv('MFA_REQUIRED_ROLES', '' if is_manage_py_test(sys.argv) else 'superadmin,admin').split(',')
    if r.strip()
]
MFA_TOTP_ISSUER = os.getenv('MFA_TOTP_ISSUER', 'DECSI Loan Hub').strip() or 'DECSI Loan Hub'
# Longest staff delegation (cover) an admin may approve, in days.
DELEGATION_MAX_DAYS = int(os.getenv('DELEGATION_MAX_DAYS', '30') or '30')
SESSION_IDLE_TIMEOUT = int(os.getenv('SESSION_IDLE_TIMEOUT', '1800') or '1800')
SESSION_IDLE_WARNING_SECONDS = int(os.getenv('SESSION_IDLE_WARNING_SECONDS', '120') or '120')
_session_age = os.getenv('SESSION_COOKIE_AGE', '').strip()
if _session_age.isdigit():
    SESSION_COOKIE_AGE = int(_session_age)
SESSION_EXPIRE_AT_BROWSER_CLOSE = os.getenv(
    'SESSION_EXPIRE_AT_BROWSER_CLOSE', 'True'
).strip().lower() in ('1', 'true', 'yes', 'on')

# Ado Pay — DECSI's mobile wallet; collects every loan processing fee
# (Digital Apply and branch loans). Without ADOPAY_BASE_URL + ADOPAY_API_KEY the
# hub runs in mock mode. Endpoint paths are configurable until DECSI publishes
# the merchant API contract.
ADOPAY_BASE_URL = os.getenv('ADOPAY_BASE_URL', '').strip().rstrip('/')
ADOPAY_API_KEY = os.getenv('ADOPAY_API_KEY', '').strip()
ADOPAY_MERCHANT_ID = os.getenv('ADOPAY_MERCHANT_ID', '').strip()
# Merchant / till code customers pay to when staff enter a reference instead
ADOPAY_MERCHANT_CODE = os.getenv('ADOPAY_MERCHANT_CODE', '').strip()
ADOPAY_CURRENCY = os.getenv('ADOPAY_CURRENCY', 'ETB').strip() or 'ETB'
ADOPAY_TIMEOUT = int(os.getenv('ADOPAY_TIMEOUT', '20'))
ADOPAY_FORCE_MOCK = os.getenv('ADOPAY_FORCE_MOCK', '').lower() in ('1', 'true', 'yes')
ADOPAY_REQUEST_PATH = os.getenv('ADOPAY_REQUEST_PATH', '/v1/payments/request')
ADOPAY_STATUS_PATH = os.getenv('ADOPAY_STATUS_PATH', '/v1/payments/{tx_ref}')
ADOPAY_LOOKUP_PATH = os.getenv('ADOPAY_LOOKUP_PATH', '/v1/transactions/{reference}')
# HMAC-SHA256 secret for webhook signatures (header ADOPAY_SIGNATURE_HEADER)
ADOPAY_WEBHOOK_SECRET = os.getenv('ADOPAY_WEBHOOK_SECRET', '').strip()
ADOPAY_SIGNATURE_HEADER = os.getenv('ADOPAY_SIGNATURE_HEADER', 'X-AdoPay-Signature').strip()
# Public URL Ado Pay calls back (full URL); blank = status is polled instead
ADOPAY_CALLBACK_URL = os.getenv('ADOPAY_CALLBACK_URL', '').strip()
# A payment request still waiting on the customer's phone is reused, not sent again,
# until this many minutes have passed (stops repeated clicks charging twice).
ADOPAY_RESEND_AFTER_MINUTES = int(os.getenv('ADOPAY_RESEND_AFTER_MINUTES', '5'))

# Optional SMS gateway for applicant OTP / status (POST JSON: to, message)
APPLICANT_SMS_URL = os.getenv('APPLICANT_SMS_URL', '').strip()
APPLICANT_SMS_API_KEY = os.getenv('APPLICANT_SMS_API_KEY', '').strip()

# Committee notifications (optional email; in-app always created)
SITE_URL = os.getenv('SITE_URL', 'http://localhost:8000')
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@decsi.local')
EMAIL_BACKEND = os.getenv('EMAIL_BACKEND', 'django.core.mail.backends.console.EmailBackend')
EMAIL_HOST = os.getenv('EMAIL_HOST', '')
EMAIL_PORT = int(os.getenv('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.getenv('EMAIL_HOST_USER', '')
EMAIL_HOST_PASSWORD = os.getenv('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_TLS = os.getenv('EMAIL_USE_TLS', 'True') == 'True'
DEFAULT_FROM_EMAIL = os.getenv('DEFAULT_FROM_EMAIL', 'noreply@decsi.local')
# After the Ado Pay fee is confirmed, create LoanRequest + branch queue when docs are complete.
DECSI_AUTO_QUEUE_ON_PAID = os.getenv('DECSI_AUTO_QUEUE_ON_PAID', 'True').lower() in ('1', 'true', 'yes')

# Branch customer queue
QUEUE_OPEN_HOUR = int(os.getenv('QUEUE_OPEN_HOUR', '8'))
QUEUE_CLOSE_HOUR = int(os.getenv('QUEUE_CLOSE_HOUR', '17'))
QUEUE_SLOT_MINUTES = int(os.getenv('QUEUE_SLOT_MINUTES', '30'))
QUEUE_SLOT_CAPACITY = int(os.getenv('QUEUE_SLOT_CAPACITY', '3'))
QUEUE_BOOKING_DAYS_AHEAD = int(os.getenv('QUEUE_BOOKING_DAYS_AHEAD', '14'))
QUEUE_DEFAULT_SERVICE_MINUTES = int(os.getenv('QUEUE_DEFAULT_SERVICE_MINUTES', '15'))

# Group lending
GROUP_LENDING_MIN_MEMBERS = int(os.getenv('GROUP_LENDING_MIN_MEMBERS', '3'))
GROUP_LENDING_MAX_MEMBERS = int(os.getenv('GROUP_LENDING_MAX_MEMBERS', '30'))

# Document OCR (Tesseract language packs: eng, amh, tir). Packs not installed are skipped.
DOCUMENT_OCR_LANG = os.getenv('DOCUMENT_OCR_LANG', 'eng+amh+tir')

# Core banking / party customer lookup (Sheet 1 intake)
DECSI_BASE_URL = os.getenv('DECSI_BASE_URL', '').rstrip('/')
DECSI_CUSTOMER_TIMEOUT = int(os.getenv('DECSI_CUSTOMER_TIMEOUT', '8'))
DECSI_CUSTOMER_FORCE_MOCK = os.getenv('DECSI_CUSTOMER_FORCE_MOCK', '').lower() in ('1', 'true', 'yes')
# Silent mock fallback after live failure:
# - explicit True/False from env wins
# - otherwise: allow fallback only when no DECSI_BASE_URL (pure demo); refuse silent fallback when live URL is set
_fallback_raw = os.getenv('DECSI_CUSTOMER_FALLBACK_MOCK', '').strip().lower()
if _fallback_raw in ('1', 'true', 'yes'):
    DECSI_CUSTOMER_FALLBACK_MOCK = True
elif _fallback_raw in ('0', 'false', 'no'):
    DECSI_CUSTOMER_FALLBACK_MOCK = False
else:
    DECSI_CUSTOMER_FALLBACK_MOCK = not bool(os.getenv('DECSI_BASE_URL', '').strip())
DECSI_CUSTOMER_DETAIL_PATH = os.getenv(
    'DECSI_CUSTOMER_DETAIL_PATH',
    '/getCusByCusNo/api/v1.0.0/party/custid/{cid}/custdets',
)
DECSI_TRANSACTIONS_PATH = os.getenv(
    'DECSI_TRANSACTIONS_PATH',
    '/getCusByCusNo/api/v1.0.0/party/custid/{cid}/transactions',
)

# CBS / Temenos — outstanding + disbursement booking (PortfolioLedgerAdapter)
# auto = use DecsiCbsLedgerAdapter when mock ledger or DECSI_BASE_URL enabled
DECSI_LEDGER_ADAPTER = os.getenv('DECSI_LEDGER_ADAPTER', 'auto').strip().lower()  # auto|cbs|stub
DECSI_CBS_ENABLED = os.getenv('DECSI_CBS_ENABLED', 'True').lower() in ('1', 'true', 'yes')
# When True (default), mock outstanding/booking works offline without DECSI_BASE_URL
DECSI_CBS_USE_MOCK_LEDGER = os.getenv('DECSI_CBS_USE_MOCK_LEDGER', 'True').lower() in ('1', 'true', 'yes')
DECSI_CBS_FORCE_MOCK = os.getenv('DECSI_CBS_FORCE_MOCK', '').lower() in ('1', 'true', 'yes')
DECSI_CBS_TIMEOUT = int(os.getenv('DECSI_CBS_TIMEOUT', os.getenv('DECSI_CUSTOMER_TIMEOUT', '8')))
DECSI_CBS_API_KEY = os.getenv('DECSI_CBS_API_KEY', '').strip()
DECSI_OUTSTANDING_PATH = os.getenv(
    'DECSI_OUTSTANDING_PATH',
    '/getCusByCusNo/api/v1.0.0/party/custid/{cid}/outstanding',
)
DECSI_DISBURSE_PATH = os.getenv(
    'DECSI_DISBURSE_PATH',
    '/loanDisburse/api/v1.0.0/loans/disburse',
)
# Ledger mode: live (Temenos APIs) | manual (no ledger API: CBS team books in Temenos, officer
# records the Temenos loan account) | mock (demo). Empty = live when DECSI_BASE_URL is set, else mock.
# DECSI production today: manual. Customer lookup still uses DECSI_BASE_URL in every mode.
DECSI_CBS_LEDGER_MODE = os.getenv('DECSI_CBS_LEDGER_MODE', '').strip().lower()
# When True, officer "Mark disbursed" books in CBS first (required success)
DECSI_CBS_BOOK_ON_DISBURSE = os.getenv('DECSI_CBS_BOOK_ON_DISBURSE', 'True').lower() in ('1', 'true', 'yes')
# Credit Intelligence CBS totals: every scoped customer is looked up (no cap), this many
# at a time, and the totals are cached this many seconds (0 = no cache).
DECSI_PORTFOLIO_WORKERS = int(os.getenv('DECSI_PORTFOLIO_WORKERS', '8'))
DECSI_PORTFOLIO_CACHE_SECONDS = int(os.getenv('DECSI_PORTFOLIO_CACHE_SECONDS', '300'))

# Qualified e-signature (PKI). Empty = off: pad + SMS OTP signing only.
# 'mock' = test provider for local/demo (blocked by the go-live check when DEBUG is off).
ESIGN_QUALIFIED_PROVIDER = os.getenv('ESIGN_QUALIFIED_PROVIDER', '').strip().lower()

# Fayda National ID (NIDP / VeriFayda eKYC). Empty FAYDA_BASE_URL = mock catalog.
FAYDA_ENABLED = os.getenv('FAYDA_ENABLED', 'True').lower() in ('1', 'true', 'yes')
FAYDA_BASE_URL = os.getenv('FAYDA_BASE_URL', '').rstrip('/')
FAYDA_FORCE_MOCK = os.getenv('FAYDA_FORCE_MOCK', '').lower() in ('1', 'true', 'yes')
_fayda_fb = os.getenv('FAYDA_FALLBACK_MOCK', '').strip().lower()
if _fayda_fb in ('1', 'true', 'yes'):
    FAYDA_FALLBACK_MOCK = True
elif _fayda_fb in ('0', 'false', 'no'):
    FAYDA_FALLBACK_MOCK = False
else:
    FAYDA_FALLBACK_MOCK = not bool(os.getenv('FAYDA_BASE_URL', '').strip())
FAYDA_TIMEOUT = int(os.getenv('FAYDA_TIMEOUT', '12') or 12)
FAYDA_API_KEY = os.getenv('FAYDA_API_KEY', '').strip()
FAYDA_CLIENT_ID = os.getenv('FAYDA_CLIENT_ID', '').strip()
FAYDA_PARTNER_ID = os.getenv('FAYDA_PARTNER_ID', '').strip()
FAYDA_EKYC_PATH = os.getenv('FAYDA_EKYC_PATH', '/ekyc/{fin}')
FAYDA_EKYC_METHOD = os.getenv('FAYDA_EKYC_METHOD', 'GET').strip().upper() or 'GET'
FAYDA_OTP_SEND_PATH = os.getenv('FAYDA_OTP_SEND_PATH', '/otp/send')
FAYDA_OTP_VERIFY_PATH = os.getenv('FAYDA_OTP_VERIFY_PATH', '/otp/verify')
FAYDA_MOCK_OTP = os.getenv('FAYDA_MOCK_OTP', '123456').strip() or '123456'
FAYDA_ALLOW_LOOKUP_WITHOUT_OTP = os.getenv(
    'FAYDA_ALLOW_LOOKUP_WITHOUT_OTP', '',
).lower() in ('1', 'true', 'yes')
_fayda_otp = os.getenv('FAYDA_REQUIRE_OTP', '').strip().lower()
if _fayda_otp in ('1', 'true', 'yes'):
    FAYDA_REQUIRE_OTP = True
elif _fayda_otp in ('0', 'false', 'no'):
    FAYDA_REQUIRE_OTP = False
else:
    FAYDA_REQUIRE_OTP = None  # auto: required only when live URL is set

# Sanctions / PEP name screening → Fraud/AML compliance desk
# mock = built-in demo watchlist; http = POST JSON to vendor URL; off = disabled
SANCTIONS_PROVIDER = os.getenv('SANCTIONS_PROVIDER', 'mock').strip().lower()
SANCTIONS_FORCE_MOCK = os.getenv('SANCTIONS_FORCE_MOCK', '').lower() in ('1', 'true', 'yes')
SANCTIONS_HTTP_URL = os.getenv('SANCTIONS_HTTP_URL', '').rstrip('/')
SANCTIONS_HTTP_PATH = os.getenv('SANCTIONS_HTTP_PATH', '/screen').strip()
SANCTIONS_HTTP_API_KEY = os.getenv('SANCTIONS_HTTP_API_KEY', '').strip()
SANCTIONS_HTTP_TIMEOUT = int(os.getenv('SANCTIONS_HTTP_TIMEOUT', '8'))
SANCTIONS_HTTP_FALLBACK_MOCK = os.getenv('SANCTIONS_HTTP_FALLBACK_MOCK', 'True').lower() in (
    '1', 'true', 'yes',
)
# Comma-separated extra demo names that always hit (offline UAT)
SANCTIONS_DEMO_EXTRA_NAMES = os.getenv('SANCTIONS_DEMO_EXTRA_NAMES', '')
SANCTIONS_KEEP_RAW = os.getenv('SANCTIONS_KEEP_RAW', '').lower() in ('1', 'true', 'yes')

# --- Collateral map providers -------------------------------------------------
# Prefer Google Maps (browser Maps JS API) when GOOGLE_MAPS_API_KEY is set.
# Without keys: Leaflet + CARTO/Esri (no Gebeta). "manual" = coordinates only.
# Docs: https://developers.google.com/maps/documentation/javascript
GOOGLE_MAPS_API_KEY = os.getenv('GOOGLE_MAPS_API_KEY', '').strip()
# auto | google | leaflet | leaflet_manual | gebeta | manual
# Legacy alias leaflet_osm → leaflet_manual. Gebeta only if GEBETA_MAPS_API_KEY set.
COLLATERAL_MAP_PROVIDER = os.getenv(
    'COLLATERAL_MAP_PROVIDER',
    os.getenv(
        'COLLATERAL_MAP_TILES_PROVIDER',
        os.getenv('GEBETA_MAPS_TILES_PROVIDER', 'auto'),
    ),
).strip().lower()
COLLATERAL_MAP_TILES_PROVIDER = COLLATERAL_MAP_PROVIDER
# auto | google | gebeta | nominatim
COLLATERAL_MAP_GEOCODE_PROVIDER = os.getenv(
    'COLLATERAL_MAP_GEOCODE_PROVIDER',
    os.getenv('GEBETA_MAPS_GEOCODE_PROVIDER', 'auto'),
).strip().lower()

# Gebeta Maps — optional Ethiopia-local geocoding + MapLibre tiles
# Docs: https://docs.gebeta.app/docs · JS tiles: https://github.com/AfriGebeta/gebeta-tiles-js
GEBETA_MAPS_API_KEY = os.getenv('GEBETA_MAPS_API_KEY', '').strip()
GEBETA_MAPS_GEOCODE_URL = os.getenv(
    'GEBETA_MAPS_GEOCODE_URL',
    'https://mapapi.gebeta.app/api/v1/route/geocoding',
).rstrip('/')
GEBETA_MAPS_TIMEOUT = int(os.getenv('GEBETA_MAPS_TIMEOUT', '8'))
# Keep legacy names for older .env files
GEBETA_MAPS_GEOCODE_PROVIDER = COLLATERAL_MAP_GEOCODE_PROVIDER
GEBETA_MAPS_TILES_PROVIDER = COLLATERAL_MAP_PROVIDER
GEBETA_MAPS_STYLE_STANDARD = os.getenv(
    'GEBETA_MAPS_STYLE_STANDARD',
    'https://tiles.gebeta.app/styles/standard/style.json',
)
GEBETA_MAPS_STYLE_SATELLITE = os.getenv(
    'GEBETA_MAPS_STYLE_SATELLITE',
    'https://tiles.gebeta.app/styles/raster/raster.json',
)
GEBETA_MAPS_STYLE_TERRAIN = os.getenv(
    'GEBETA_MAPS_STYLE_TERRAIN',
    'https://tiles.gebeta.app/styles/standard/terrain/terrain.json',
)

# HTTPS reverse proxy for tablet field visits (see docker-compose.https.yml)
# Phones opening http://<ip>:8000 get no GPS or camera (browsers allow them only
# on https). Field pages link to the same page on this HTTPS port: 8443 for the
# docker-compose.https.yml overlay, 443 for production nginx.
FIELD_HTTPS_PORT = (os.getenv('FIELD_HTTPS_PORT') or os.getenv('HTTPS_PORT') or '8443').strip()

if os.getenv('USE_HTTPS_PROXY', '') == '1':
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    USE_X_FORWARDED_HOST = True
    # Default off: Secure cookies break login on http://LAN:8000 and are often
    # dropped by mobile browsers on self-signed https://LAN:8443.
    # Set HTTPS_SECURE_COOKIES=1 only with a trusted/public TLS cert.
    _secure_cookies = os.getenv('HTTPS_SECURE_COOKIES', '0') == '1'
    SESSION_COOKIE_SECURE = _secure_cookies
    CSRF_COOKIE_SECURE = _secure_cookies

_csrf_trusted = os.getenv('CSRF_TRUSTED_ORIGINS', '').strip()
_csrf_origins = [o.strip() for o in _csrf_trusted.split(',') if o.strip()] if _csrf_trusted else []
# Field HTTPS: do not pin CSRF to a single LAN IP. Same-origin POSTs use the
# request Host (whatever DHCP assigned). Localhost is listed for laptop tests.
_site_url = os.getenv('SITE_URL', '').strip().rstrip('/')
if _site_url.startswith(('https://', 'http://')) and _site_url not in _csrf_origins:
    _csrf_origins.append(_site_url)
if os.getenv('USE_HTTPS_PROXY', '') == '1':
    for _base in ('https://localhost:8443', 'https://127.0.0.1:8443'):
        if _base not in _csrf_origins:
            _csrf_origins.append(_base)
if _csrf_origins:
    CSRF_TRUSTED_ORIGINS = _csrf_origins

# ---------------------------------------------------------------------------
# Agentic Assist chatbot (OpenAI tool-calling; stub without key)
# ---------------------------------------------------------------------------
# Recommendation: OpenAI GPT-4o-mini — strong function calling, low cost.
# Azure OpenAI: set OPENAI_BASE_URL to the deployment URL and OPENAI_API_VERSION.
AGENT_LLM_PROVIDER = os.getenv('AGENT_LLM_PROVIDER', 'auto').strip().lower()  # auto|openai|stub
OPENAI_API_KEY = os.getenv('OPENAI_API_KEY', '').strip()
OPENAI_BASE_URL = os.getenv('OPENAI_BASE_URL', 'https://api.openai.com/v1').strip().rstrip('/')
OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'gpt-4o-mini').strip() or 'gpt-4o-mini'
OPENAI_API_VERSION = os.getenv('OPENAI_API_VERSION', '').strip()  # Azure only, e.g. 2024-08-01-preview
AGENT_LLM_TIMEOUT = int(os.getenv('AGENT_LLM_TIMEOUT', '60') or '60')
# Assistant messages per user per hour (0 = no limit). Off under tests.
AGENT_MAX_TURNS_PER_HOUR = 0 if is_manage_py_test(sys.argv) else int(os.getenv('AGENT_MAX_TURNS_PER_HOUR', '60') or '0')

# Credit Intelligence operational alert thresholds (days)
CI_AGING_APPRAISAL_DAYS = int(os.getenv('CI_AGING_APPRAISAL_DAYS', '7') or '7')
CI_COMMITTEE_SLA_DAYS = int(os.getenv('CI_COMMITTEE_SLA_DAYS', '5') or '5')

# --- Operations alerts ---------------------------------------------------
# ADMINS gets an email for every server error (HTTP 500) and for the hourly
# check_ops_health alerts (old backup, low disk). Comma-separated addresses.
ADMINS = [
    (addr.split('@')[0], addr)
    for addr in (a.strip() for a in os.getenv('ADMINS', '').split(','))
    if addr and '@' in addr
]
SERVER_EMAIL = os.getenv('SERVER_EMAIL', DEFAULT_FROM_EMAIL)
EMAIL_SUBJECT_PREFIX = os.getenv('EMAIL_SUBJECT_PREFIX', '[DECSI Loan Hub] ')
OPS_BACKUP_DIR = os.getenv('OPS_BACKUP_DIR', '/backups')

# CBS loan file import folder: CSV / .xlsx files dropped here are applied by the hourly job
# (then moved to processed/ or failed/). Empty = upload through the screen only.
CBS_IMPORT_DIR = os.getenv('CBS_IMPORT_DIR', '')
OPS_BACKUP_MAX_AGE_HOURS = int(os.getenv('OPS_BACKUP_MAX_AGE_HOURS', '26') or '26')
OPS_MIN_FREE_DISK_PERCENT = int(os.getenv('OPS_MIN_FREE_DISK_PERCENT', '10') or '10')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'require_debug_false': {'()': 'django.utils.log.RequireDebugFalse'},
    },
    'formatters': {
        'console': {
            'format': '{levelname} {asctime} {name} {message}',
            'style': '{',
        },
        # Security audit events are already JSON; keep the line machine-readable.
        'audit_json': {
            'format': 'decsi-loan-hub {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'console',
        },
        'mail_admins': {
            'level': 'ERROR',
            'class': 'django.utils.log.AdminEmailHandler',
            'filters': ['require_debug_false'],
        },
        'audit_console': {
            'class': 'logging.StreamHandler',
            'formatter': 'audit_json',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': os.getenv('LOG_LEVEL', 'INFO'),
    },
    'loggers': {
        'django.security': {
            'handlers': ['console'],
            'level': 'INFO',
            'propagate': False,
        },
        'django.request': {
            'handlers': ['console', 'mail_admins'],
            'level': 'WARNING',
            'propagate': False,
        },
        # Sign-in, lockout, MFA, password and user-admin events (loans.security.log_security_event).
        'decsi.security_audit': {
            'handlers': ['audit_console'],
            'level': 'INFO',
            'propagate': False,
        },
    },
}

# Optional: also send security audit events straight to DECSI's SIEM / syslog server.
# SECURITY_SYSLOG_HOST=siem.decsi.local  SECURITY_SYSLOG_PORT=514  SECURITY_SYSLOG_PROTOCOL=udp|tcp
_SYSLOG_HOST = os.getenv('SECURITY_SYSLOG_HOST', '').strip()
if _SYSLOG_HOST:
    import socket as _socket

    LOGGING['handlers']['audit_syslog'] = {
        'class': 'logging.handlers.SysLogHandler',
        'address': (_SYSLOG_HOST, int(os.getenv('SECURITY_SYSLOG_PORT', '514') or '514')),
        'socktype': (
            _socket.SOCK_STREAM if os.getenv('SECURITY_SYSLOG_PROTOCOL', 'udp').strip().lower() == 'tcp'
            else _socket.SOCK_DGRAM
        ),
        'facility': 'auth',
        'formatter': 'audit_json',
    }
    LOGGING['loggers']['decsi.security_audit']['handlers'].append('audit_syslog')

if os.getenv('USE_HTTPS_PROXY', '') == '1' and os.getenv('HTTPS_SECURE_COOKIES', '0') == '1':
    SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '31536000') or '0')
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False)
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', default=False)

_prod_errors = production_setting_errors(
    debug=DEBUG,
    secret_key=SECRET_KEY,
    allowed_hosts=ALLOWED_HOSTS,
    db_password=os.getenv('DB_PASSWORD', 'decsiloandbpassword'),
    allow_any_host=_https_allow_any_host(),
)
if CREDITNEXA_ROLE in ('core', 'front') and not DEBUG and len(FRONTLINK_SECRET) < 32:
    _prod_errors.append(
        f'CREDITNEXA_ROLE={CREDITNEXA_ROLE} needs FRONTLINK_SECRET (the same 32+ character '
        'secret on the core and the front).'
    )
if _prod_errors and not is_manage_py_test(sys.argv):
    raise ImproperlyConfigured(' '.join(_prod_errors))
