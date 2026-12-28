"""Language for customer pages: Tigrinya by default, English one tap away.

Only customer pages switch language (Digital Apply and the public consultation queue);
the staff hub, admin and partner pages always render in English. The choice is kept in
the ``decsi_lang`` cookie and, for signed-in applicants, on their account so SMS and
notices reach them in the same language.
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
        if is_customer_page(getattr(request, 'resolver_match', None)):
            lang = language_for_request(request)
            translation.activate(lang)
            request.LANGUAGE_CODE = lang
            request.customer_page = True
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
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME, lang, max_age=settings.LANGUAGE_COOKIE_AGE,
        samesite=settings.LANGUAGE_COOKIE_SAMESITE, secure=request.is_secure(),
    )
    try:
        from applicant_portal.auth import SESSION_APPLICANT_KEY
        from applicant_portal.models import ApplicantAccount
        pk = request.session.get(SESSION_APPLICANT_KEY)
        if pk:
            ApplicantAccount.objects.filter(pk=pk).update(preferred_language=lang)
    except Exception:
        pass
    return response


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
