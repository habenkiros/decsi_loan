"""Language for customer pages (Tigrinya by default) and staff hub pages (each user's choice).

Customer pages (Digital Apply, the consultation queue, remote signing) default to Tigrinya.
Hub pages follow the signed-in user's ``preferred_language`` (staff default to English);
Django admin is always English. The choice is kept in the ``decsi_lang`` cookie and on the
applicant's or staff member's account, so SMS, notices and the daily digest match.
"""
from contextlib import contextmanager

from django.conf import settings
from django.utils import translation

CUSTOMER_NAMESPACES = {'applicant_portal'}
CUSTOMER_URL_NAMES = {
    ('branch_queue', 'join'), ('branch_queue', 'slots'), ('branch_queue', 'ticket_status'),
    ('', 'remote_agreement_sign'),
}
SUPPORTED = {code for code, _ in getattr(settings, 'LANGUAGES', [])} or {'en'}



HUB_COOKIE = 'decsi_hub_lang'  # staff pages; customers use settings.LANGUAGE_COOKIE_NAME

def default_language() -> str:
    lang = getattr(settings, 'CUSTOMER_DEFAULT_LANGUAGE', 'ti')
    return lang if lang in SUPPORTED else 'en'


def normalise(lang) -> str:
    lang = (lang or '').strip().lower()[:5]
    return lang if lang in SUPPORTED else default_language()


def is_customer_page(match) -> bool:
    if match is None:
        return False
    if match.namespace in CUSTOMER_NAMESPACES:
        return True
    return (match.namespace, match.url_name) in CUSTOMER_URL_NAMES


def staff_language(request) -> str:
    """Hub pages: the signed-in user's own choice; before sign-in, the browser's cookie.

    Staff default to English. Django admin always stays English.
    """
    if request.path.startswith('/admin/'):
        return 'en'
    user = getattr(request, 'user', None)
    if user is not None and user.is_authenticated:
        lang = getattr(user, 'preferred_language', '') or 'en'
    else:
        lang = request.COOKIES.get(HUB_COOKIE) or 'en'
    return lang if lang in SUPPORTED else 'en'


def language_for_request(request) -> str:
    return normalise(request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME))


class CustomerLanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        translation.activate(settings.LANGUAGE_CODE)
        request.LANGUAGE_CODE = translation.get_language()
        try:
            response = self.get_response(request)
        finally:
            translation.deactivate()
        return response

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = getattr(request, 'resolver_match', None)
        if is_customer_page(match):
            lang = language_for_request(request)
            request.customer_page = True
        else:
            lang = staff_language(request)
        if lang:
            translation.activate(lang)
            request.LANGUAGE_CODE = lang
        return None


@contextmanager
def customer_language(lang):
    """Render SMS / notices in a customer's language, whatever the current request is."""
    with translation.override(normalise(lang)):
        yield


def set_language(request):
    """POST lang=ti|en, next=<path>: remember the customer's language and go back."""
    from django.http import HttpResponseRedirect
    from django.utils.http import url_has_allowed_host_and_scheme
    from django.views.decorators.http import require_POST  # noqa: F401  (documented: POST only)

    if request.method != 'POST':
        from django.http import HttpResponseNotAllowed
        return HttpResponseNotAllowed(['POST'])
    lang = normalise(request.POST.get('lang'))
    nxt = request.POST.get('next') or '/'
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        nxt = '/'
    response = HttpResponseRedirect(nxt)
    hub = not _is_customer_path(nxt)
    response.set_cookie(
        HUB_COOKIE if hub else settings.LANGUAGE_COOKIE_NAME, lang, max_age=settings.LANGUAGE_COOKIE_AGE,
        samesite=settings.LANGUAGE_COOKIE_SAMESITE, secure=request.is_secure(),
    )
    if hub:
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            from django.contrib.auth import get_user_model

            get_user_model().objects.filter(pk=user.pk).update(preferred_language=lang)
        return response
    try:
        from applicant_portal.auth import SESSION_APPLICANT_KEY
        from applicant_portal.models import ApplicantAccount
        pk = request.session.get(SESSION_APPLICANT_KEY)
        if pk:
            ApplicantAccount.objects.filter(pk=pk).update(preferred_language=lang)
    except Exception:
        pass
    return response


def _is_customer_path(path: str) -> bool:
    from django.urls import Resolver404, resolve
    from urllib.parse import urlsplit

    try:
        return is_customer_page(resolve(urlsplit(path).path or '/'))
    except Resolver404:
        return False


def remember_staff_language(sender, request, user, **kwargs):
    """Staff sign-in: a language picked on the sign-in page becomes the user's hub language."""
    lang = request.COOKIES.get(HUB_COOKIE) if request is not None else None
    if lang in SUPPORTED and getattr(user, 'preferred_language', lang) != lang:
        from django.contrib.auth import get_user_model

        get_user_model().objects.filter(pk=user.pk).update(preferred_language=lang)
        user.preferred_language = lang


def remember_for_account(account, request) -> None:
    """Keep the account's language in step with the page language (sign-in, register)."""
    lang = language_for_request(request)
    if account and getattr(account, 'preferred_language', None) != lang:
        type(account).objects.filter(pk=account.pk).update(preferred_language=lang)
        account.preferred_language = lang


def customer_date(value, *, with_time: bool = False) -> str:
    """'01 Sep 2026' in English; '01/09/2026' in Tigrinya (no English month names)."""
    if not value:
        return ''
    lang = (translation.get_language() or '').split('-')[0]
    if lang == 'en':
        fmt = '%d %b %Y, %H:%M' if with_time else '%d %b %Y'
    else:
        fmt = '%d/%m/%Y, %H:%M' if with_time else '%d/%m/%Y'
    try:
        return value.strftime(fmt)
    except Exception:
        return str(value)
