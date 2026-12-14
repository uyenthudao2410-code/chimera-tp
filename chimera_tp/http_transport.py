"""Direct urllib connections for daemon traffic with on-demand HTTPS setup."""
from __future__ import annotations

import urllib.request


if hasattr(urllib.request, "HTTPSHandler"):
    class _DeferredHTTPSHandler(urllib.request.HTTPSHandler):
        """Let urllib own TLS configuration, including on HTTP redirects.

        Some interpreters build a default SSL context as soon as an opener is
        assembled. The opener and handlers reference one another, so trust
        stores for plain HTTP polls can survive until cyclic GC. Construct the
        standard handler only for an actual HTTPS request.
        """

        def __init__(self) -> None:
            urllib.request.AbstractHTTPHandler.__init__(self)

        def https_open(self, req):
            return urllib.request.HTTPSHandler(debuglevel=self._debuglevel).https_open(req)


def direct_opener() -> urllib.request.OpenerDirector:
    """Return an independent opener with the same explicit no-proxy policy.

    Keep redirects, error processors and per-call headers local. Do not
    mutate the global urllib opener or share any request state between peers.
    """
    proxy = urllib.request.ProxyHandler({})
    if hasattr(urllib.request, "HTTPSHandler"):
        return urllib.request.build_opener(proxy, _DeferredHTTPSHandler)
    return urllib.request.build_opener(proxy)
