from django.test import RequestFactory, SimpleTestCase, override_settings
from django.core.exceptions import MiddlewareNotUsed

from loans.lan_hosts import PrivateNetworkHostMiddleware, is_private_network_host


class PrivateNetworkHostTests(SimpleTestCase):
    def test_private_addresses(self):
        for host in ('10.10.80.74', '192.168.1.5', '172.20.0.3', '127.0.0.1', '169.254.1.1', 'fd00::1'):
            self.assertTrue(is_private_network_host(host), host)
        for host in ('8.8.8.8', 'example.com', '0.0.0.0', '10.10.80.74.evil.com', ''):
            self.assertFalse(is_private_network_host(host), host)

    @override_settings(ALLOW_PRIVATE_NETWORK_HOSTS=True, ALLOWED_HOSTS=['localhost'])
    def test_lan_ip_host_is_accepted(self):
        mw = PrivateNetworkHostMiddleware(lambda r: r.get_host())
        req = RequestFactory().get('/hub/', HTTP_HOST='10.10.80.74:8000')
        self.assertEqual(mw(req), '10.10.80.74:8000')

    @override_settings(ALLOW_PRIVATE_NETWORK_HOSTS=True, ALLOWED_HOSTS=['localhost'])
    def test_public_host_still_checked(self):
        from django.core.exceptions import DisallowedHost
        mw = PrivateNetworkHostMiddleware(lambda r: r.get_host())
        req = RequestFactory().get('/hub/', HTTP_HOST='evil.example.com')
        with self.assertRaises(DisallowedHost):
            mw(req)

    @override_settings(ALLOW_PRIVATE_NETWORK_HOSTS=False)
    def test_off_switch(self):
        with self.assertRaises(MiddlewareNotUsed):
            PrivateNetworkHostMiddleware(lambda r: None)
