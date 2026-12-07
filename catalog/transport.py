"""Public-network-only proxy shared by urllib and Chromium, including redirects.

Resolve and connect here so the address checked is the address actually dialled.
The proxy is process-local; it never terminates TLS or changes certificate policy.
"""
import ipaddress
import select
import socket
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit


def web_url(url):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username is not None:
        raise ValueError('Source URL must be HTTP(S), without credentials.')
    return parsed


def public_connection(host, port):
    addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, address in addresses:
        ip = ipaddress.ip_address(address[0])
        if (not ip.is_global or ip.is_multicast or
                (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo
                                     or ip in ipaddress.ip_network('64:ff9b::/96')))):
            raise ValueError('Source resolves to a non-public address.')
    for family, kind, protocol, _, address in addresses:
        sock = socket.socket(family, kind, protocol)
        try:
            sock.settimeout(60)
            sock.connect(address)  # Numeric sockaddr: no second DNS lookup.
            return sock
        except OSError:
            sock.close()
    raise OSError('Cannot connect to source.')


class PublicProxy(BaseHTTPRequestHandler):
    # Avoid buffering request bytes that need to be relayed (POSTs and tunnels).
    rbufsize = 0

    def log_message(self, *args):
        pass

    def do_CONNECT(self):
        self.forward(tunnel=True)

    def do_GET(self):
        self.forward()

    do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET

    def forward(self, tunnel=False):
        self.close_connection = True
        try:
            target = web_url('https://' + self.path if tunnel else self.path)
            upstream = public_connection(target.hostname, target.port or (443 if target.scheme == 'https' else 80))
        except (ValueError, OSError):
            self.send_error(502, 'Source destination blocked or unavailable')
            return
        with upstream:
            try:
                if tunnel:
                    self.send_response(200, 'Connection established')
                    self.end_headers()
                else:
                    path = target.path or '/'
                    if target.query:
                        path += '?' + target.query
                    headers = [(k, v) for k, v in self.headers.items()
                               if k.lower() not in ('host', 'connection', 'proxy-connection', 'proxy-authorization')]
                    headers += [('Host', target.netloc), ('Connection', 'close')]
                    request = f'{self.command} {path} HTTP/1.1\r\n'
                    request += ''.join(f'{k}: {v}\r\n' for k, v in headers) + '\r\n'
                    upstream.sendall(request.encode('latin-1'))
                while True:
                    ready, _, _ = select.select([self.connection, upstream], [], [], 60)
                    if not ready:
                        return
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (upstream if source is self.connection else self.connection).sendall(data)
            except OSError:
                pass


_lock = threading.Lock()
_proxy = None


def proxy_url():
    global _proxy
    with _lock:
        if _proxy is None:
            _proxy = ThreadingHTTPServer(('127.0.0.1', 0), PublicProxy)
            threading.Thread(target=_proxy.serve_forever, daemon=True, name='source-proxy').start()
        return f'http://127.0.0.1:{_proxy.server_port}'


class RequiredProxy(urllib.request.ProxyHandler):
    def proxy_open(self, request, proxy, scheme):
        # urllib's default handler honours NO_PROXY, including localhost.
        web_url(request.full_url)
        request.set_proxy(urlsplit(proxy).netloc, scheme)


class WebRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        web_url(newurl)
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def urlopen(request, *, timeout, context):
    web_url(request.full_url)
    proxy = proxy_url()
    opener = urllib.request.build_opener(
        RequiredProxy({'http': proxy, 'https': proxy}), WebRedirect(),
        urllib.request.HTTPSHandler(context=context))
    return opener.open(request, timeout=timeout)
