"""テスト用の mitmproxy のアドオン。署名が済んだ要求を、AWS の代用品に向け直します。

本体のアドオン (proxy/agentbox_proxy.py) の後に読み込みます。本体の判定と署名は、
本番と同じ宛先のホスト名に対して行われ、その後で、送り先だけを差し替えます。

  AGENTBOX_TEST_UPSTREAM  代用品の "ホスト:ポート"
"""

import os

from mitmproxy import http


class Redirect:
    def request(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None:
            return
        original = flow.request.pretty_host
        host, _, port = os.environ["AGENTBOX_TEST_UPSTREAM"].partition(":")
        flow.request.scheme = "http"
        flow.request.host = host
        flow.request.port = int(port)
        flow.request.headers["Host"] = original


addons = [Redirect()]
