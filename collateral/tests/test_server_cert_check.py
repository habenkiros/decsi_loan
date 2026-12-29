"""Phone setup page: does the server's HTTPS certificate match the CA offered to phones?"""

import datetime
import ipaddress
import socket
import ssl
import tempfile
import threading
from pathlib import Path
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from collateral import offline_views
from collateral.offline_views import assess_server_certificate

HOST = '10.10.16.155'


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _key():
    return ec.generate_private_key(ec.SECP256R1())


def make_ca(cn='DECSI Field Local CA'):
    key = _key()
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(_name(cn)).issuer_name(_name(cn))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    return cert, key


def make_leaf(ca=None, ips=(HOST,), dns=('localhost',), days=365):
    key = _key()
    now = datetime.datetime.now(datetime.timezone.utc)
    issuer_cert, issuer_key = ca if ca else (None, key)
    san = [x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in ips]
    cert = (
        x509.CertificateBuilder().subject_name(_name('decsi-field-local'))
        .issuer_name(issuer_cert.subject if issuer_cert else _name('decsi-field-local'))
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=2)).not_valid_after(now + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .sign(issuer_key, hashes.SHA256())
    )
    return cert, key


def der(cert):
    return cert.public_bytes(serialization.Encoding.DER)


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM)


class AssessCertificateTests(SimpleTestCase):
    def setUp(self):
        self.ca = make_ca()

    def test_leaf_from_offered_ca_covering_the_address_is_ok(self):
        leaf, _ = make_leaf(self.ca)
        r = assess_server_certificate(der(leaf), pem(self.ca[0]), HOST)
        self.assertEqual(r['state'], 'ok', r['problems'])
        self.assertEqual(len(r['ca_fingerprint'].split(':')), 32)

    def test_self_signed_server_certificate(self):
        leaf, _ = make_leaf(None)
        r = assess_server_certificate(der(leaf), pem(self.ca[0]), HOST)
        self.assertEqual(r['state'], 'mismatch')
        self.assertIn('self-signed', r['problems'][0])

    def test_certificate_from_another_ca(self):
        other = make_ca('DECSI Field Local CA')  # same name, different key: the dev PC's CA
        leaf, _ = make_leaf(other)
        r = assess_server_certificate(der(leaf), pem(self.ca[0]), HOST)
        self.assertEqual(r['state'], 'mismatch')
        self.assertIn('not by the certificate offered in step 1', r['problems'][0])

    def test_address_not_listed(self):
        leaf, _ = make_leaf(self.ca, ips=('192.168.1.5',))
        r = assess_server_certificate(der(leaf), pem(self.ca[0]), HOST)
        self.assertEqual(r['state'], 'mismatch')
        self.assertIn(f'does not list {HOST}', r['problems'][0])

    def test_dns_name_and_wildcard(self):
        leaf, _ = make_leaf(self.ca, ips=(), dns=('*.decsi.local',))
        self.assertEqual(assess_server_certificate(der(leaf), pem(self.ca[0]), 'loans.decsi.local')['state'], 'ok')
        self.assertEqual(assess_server_certificate(der(leaf), pem(self.ca[0]), 'a.b.decsi.local')['state'], 'mismatch')

    def test_expired(self):
        leaf, _ = make_leaf(self.ca, days=-1)
        r = assess_server_certificate(der(leaf), pem(self.ca[0]), HOST)
        self.assertIn('The server certificate has expired.', r['problems'])

    def test_server_not_reachable(self):
        r = assess_server_certificate(None, pem(self.ca[0]), HOST)
        self.assertEqual(r['state'], 'unreachable')


class FetchServerCertificateTests(SimpleTestCase):
    """Reads the certificate a real TLS server presents, without trusting it."""

    def test_reads_certificate_from_local_tls_server(self):
        leaf, key = make_leaf(None, ips=('127.0.0.1',))
        with tempfile.TemporaryDirectory() as tmp:
            crt, keyf = Path(tmp) / 's.crt', Path(tmp) / 's.key'
            crt.write_bytes(pem(leaf))
            keyf.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(crt, keyf)
            srv = socket.create_server(('127.0.0.1', 0))
            port = srv.getsockname()[1]

            def serve():
                conn, _ = srv.accept()
                try:
                    with ctx.wrap_socket(conn, server_side=True):
                        pass
                except (ssl.SSLError, OSError):
                    pass

            t = threading.Thread(target=serve, daemon=True)
            t.start()
            try:
                got, errors = offline_views._fetch_server_cert_der([('127.0.0.1', port)])
            finally:
                t.join(timeout=5)
                srv.close()
        self.assertEqual(got, der(leaf), errors)

    def test_unreachable_targets_are_reported(self):
        got, errors = offline_views._fetch_server_cert_der([('127.0.0.1', 1)])
        self.assertIsNone(got)
        self.assertEqual(len(errors), 1)


@override_settings(ALLOWED_HOSTS=[HOST, 'testserver'])
class SetupPageCertificateCardTests(TestCase):
    def setUp(self):
        self.ca = make_ca()
        self.tmp = tempfile.TemporaryDirectory()
        self.ca_file = Path(self.tmp.name) / 'deploy' / 'https' / 'certs' / 'decsi-field-ca.crt'
        self.ca_file.parent.mkdir(parents=True)
        self.ca_file.write_bytes(pem(self.ca[0]))
        p = mock.patch.object(offline_views, '_field_ca_path', return_value=self.ca_file)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def get(self, leaf_der):
        with mock.patch.object(offline_views, '_fetch_server_cert_der', return_value=(leaf_der, [])) as fetch:
            res = self.client.get(reverse('collateral:offline_setup'), secure=True, HTTP_HOST=HOST)
        return res, fetch

    def test_mismatch_shows_the_fix(self):
        leaf, _ = make_leaf(None)
        res, fetch = self.get(der(leaf))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Phones will still show a warning')
        self.assertContains(res, f'gen_field_https_certs.sh {HOST}')
        self.assertContains(res, 'up -d --build')
        self.assertEqual(fetch.call_args[0][0], [(HOST, 443), ('nginx', 443)])

    def test_match_is_reported(self):
        leaf, _ = make_leaf(self.ca)
        res, _ = self.get(der(leaf))
        self.assertContains(res, 'matches the certificate in step 1')
        self.assertNotContains(res, 'Phones will still show a warning')

    def test_plain_http_skips_the_check(self):
        with mock.patch.object(offline_views, '_fetch_server_cert_der') as fetch:
            res = self.client.get(reverse('collateral:offline_setup'), HTTP_HOST=HOST)
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, 'Server certificate check')
        fetch.assert_not_called()
