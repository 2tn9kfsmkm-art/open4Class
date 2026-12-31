"""Qt 异步传输层，复用应用的事件循环及每台设备绑定的学校证书。"""
import json

from PySide6.QtCore import QUrl
from PySide6.QtNetwork import QNetworkRequest, QSslCertificate

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def valid_server(url):
    u = QUrl(url, QUrl.StrictMode)
    return (u.isValid() and u.host() and not u.userInfo() and not u.hasQuery()
            and not u.hasFragment() and not u.path().strip('/')
            and (u.scheme() == 'https' or (u.scheme() == 'http' and
                 u.host() in ('127.0.0.1', 'localhost', '::1'))))


def school_certificate(pem):
    """只接收控制面板导出的单份公开证书。"""
    if (len(pem) > 32768 or not pem.strip().startswith(b'-----BEGIN CERTIFICATE-----')
            or not pem.strip().endswith(b'-----END CERTIFICATE-----')
            or pem.count(b'-----BEGIN') != 1):
        raise ValueError('请选择控制面板导出的学校公开证书')
    cert = QSslCertificate(pem)
    if cert.isNull() or not cert.isSelfSigned() or cert.isBlacklisted():
        raise ValueError('学校证书无效')
    return cert


def send_request(net, server, route, body, *, token=None, user=False, ca=None):
    if not valid_server(server):
        raise ValueError('学校服务器地址无效')
    req = QNetworkRequest(QUrl(server.rstrip('/') + '/api/' + route))
    if ca:
        try:
            if req.url().scheme() != 'https':
                raise ValueError()
            config = req.sslConfiguration()
            config.setCaCertificates([school_certificate(ca.encode('ascii'))])
            req.setSslConfiguration(config)
        except (ValueError, AttributeError):
            raise ValueError('请检查学校证书和 HTTPS 地址。') from None
    req.setTransferTimeout(10000)
    req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
    if token:
        req.setRawHeader(b'Authorization' if user else b'X-Open4Class-Device', token.encode())
    if body is None:
        reply = net.get(req)
    else:
        req.setRawHeader(b'Content-Type', b'application/json')
        reply = net.post(req, json.dumps(body, ensure_ascii=False).encode())
    return reply
