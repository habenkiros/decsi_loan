"""The old browser offline mode is gone (replaced by the CreditNexa Field app).

/collateral/sw.js stays so phones that installed the old service worker pick up the
retiring one (static/js/collateral_sw.js), which clears its caches and unregisters.
"""

from pathlib import Path

from django.conf import settings
from django.http import HttpResponse
from django.views.decorators.http import require_GET


@require_GET
def retired_service_worker(request):
    path = Path(settings.BASE_DIR) / 'static' / 'js' / 'collateral_sw.js'
    response = HttpResponse(path.read_text(encoding='utf-8'), content_type='application/javascript; charset=utf-8')
    response['Service-Worker-Allowed'] = '/collateral/'
    response['Cache-Control'] = 'no-cache'
    return response
