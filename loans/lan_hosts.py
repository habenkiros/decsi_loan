"""Let phones and tablets on the same network reach the hub by IP address.

Django's ALLOWED_HOSTS cannot express "any address on the local network", and
DHCP keeps changing the laptop's or server's IP, so listing IPs in .env breaks
every few days. When ALLOW_PRIVATE_NETWORK_HOSTS is on, a request whose Host
header is a literal private-network IP (10.x, 172.16-31.x, 192.168.x,
link-local, loopback, IPv6 ULA) is accepted. Host names and public IPs still go
through the normal ALLOWED_HOSTS check.
"""

import ipaddress

from django.conf import settings
from django.core.exceptions import MiddlewareNotUsed
from django.http.request import split_domain_port


def is_private_network_host(domain):
    """True when ``domain`` (no port) is a literal private/LAN IP address."""
    try:
        ip = ipaddress.ip_address(domain)
    except ValueError:
        return False
    if ip.is_unspecified or ip.is_multicast:
        return False
    return ip.is_private


class PrivateNetworkHostMiddleware:
    """Must sit first in MIDDLEWARE, before anything calls request.get_host()."""

    def __init__(self, get_response):
        if not getattr(settings, 'ALLOW_PRIVATE_NETWORK_HOSTS', False):
            raise MiddlewareNotUsed
        self.get_response = get_response

    def __call__(self, request):
        raw_host = request._get_raw_host()
        domain, _port = split_domain_port(raw_host)
        if domain and is_private_network_host(domain):
            request.get_host = lambda: raw_host
        return self.get_response(request)
