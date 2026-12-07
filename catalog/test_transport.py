import os
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from django.test import SimpleTestCase

from . import transport


class TransportTests(SimpleTestCase):
    def test_private_and_mixed_dns_answers_never_connect(self):
        for address in ['127.0.0.1', '10.0.0.1', '169.254.169.254', '100.64.0.1',
                        '0.0.0.0', '224.0.0.1', '::1', 'fc00::1', '::ffff:127.0.0.1', '64:ff9b::7f00:1']:
            answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 80))
                       for ip in ['93.184.215.14', address]]
            with self.subTest(address=address), patch.object(socket, 'getaddrinfo', return_value=answers), \
                    patch.object(socket, 'socket') as connect:
                with self.assertRaises(ValueError):
                    transport.public_connection('source.example', 80)
                connect.assert_not_called()

    def test_connection_uses_validated_address_without_resolving_again(self):
        address = ('93.184.215.14', 443)
        with patch.object(socket, 'getaddrinfo', return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, '', address)]) as dns, \
                patch.object(socket, 'socket') as factory:
            self.assertIs(transport.public_connection('source.example', 443), factory.return_value)
            factory.return_value.connect.assert_called_once_with(address)
            dns.assert_called_once()

    def test_invalid_source_schemes_and_credentials(self):
        for url in ['file:///etc/passwd', 'ftp://example.org/file', 'http://user:pass@example.org/']:
            with self.subTest(url=url), self.assertRaises(ValueError):
                transport.web_url(url)

    def test_proxy_handles_posts_and_blocks_redirects_even_with_no_proxy(self):
        class Origin(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header('Location', 'http://127.0.0.1/private')
                self.end_headers()

            def do_POST(self):
                body = self.rfile.read(int(self.headers['Content-Length']))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        origin = ThreadingHTTPServer(('127.0.0.1', 0), Origin)
        threading.Thread(target=origin.serve_forever, daemon=True).start()
        connect = transport.public_connection

        def destination(host, port):
            if host == 'source.example':
                return socket.create_connection(origin.server_address, timeout=5)
            return connect(host, port)

        try:
            with patch.object(transport, 'public_connection', side_effect=destination), patch.dict(os.environ, {'no_proxy': '*'}):
                with transport.urlopen(Request('http://source.example/', data=b'query=grant'),
                                       timeout=5, context=ssl._create_unverified_context()) as response:
                    self.assertEqual(response.read(), b'query=grant')
                with self.assertRaises(HTTPError) as error:
                    transport.urlopen(Request('http://source.example/'), timeout=5,
                                      context=ssl._create_unverified_context())
                self.assertEqual(error.exception.code, 502)
        finally:
            origin.shutdown()
            origin.server_close()
