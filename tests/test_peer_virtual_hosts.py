"""Tests for forwarding a registered application between the two Chimera anchors."""

from unittest import TestCase
from unittest.mock import Mock, MagicMock, patch
from urllib.error import URLError

from chimera_tp.platform.substrate import PlatformSubstrate


class PeerVirtualHostTests(TestCase):
    def setUp(self):
        self.site = Mock(ephemeral=False)
        self.site.daemon.config.peer_ipv4 = "127.0.0.2"
        self.site.daemon.active_edge_peer_base.return_value = "http://127.0.0.1:9790"
        self.app = {"app": "reports", "port": 8090}
        self.site.registry.list_apps.return_value = []
        self.site.merged_apps.return_value = [self.app]
        self.host = {"Host": "reports.chimera.local"}

    def route(self, method="GET", headers=None):
        return PlatformSubstrate.handle_host_proxy(self.site, method, "/health", headers or self.host, b"payload")

    @patch("urllib.request.build_opener")
    def test_known_peer_only_app_routes_directly_to_peer(self, build_opener):
        response = MagicMock()
        response.status = 200
        response.read.return_value = b"ready"
        response.headers = {"Content-Type": "text/plain"}
        build_opener.return_value.open.return_value.__enter__.return_value = response
        self.assertEqual(self.route(), (200, "text/plain", b"ready"))
        request = build_opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:9790/health")
        hdrs = {k.lower(): v for k, v in request.header_items()}
        self.assertEqual(hdrs["host"], "reports.chimera.local")
        self.assertEqual(hdrs["x-chimera-vhost-hop"], "1")

    def test_forwarded_lookup_is_local_only(self):
        status, _, _ = self.route(headers={**self.host, "x-chimera-vhost-hop": "1"})
        self.assertEqual(status, 404)
        self.site.merged_apps.assert_not_called()
        self.site.daemon.active_edge_peer_base.assert_not_called()

    @patch("urllib.request.build_opener")
    def test_write_with_uncertain_delivery_is_not_retried(self, build_opener):
        self.site.registry.list_apps.return_value = [self.app]
        build_opener.return_value.open.side_effect = URLError(TimeoutError())
        self.assertEqual(self.route("POST")[0], 502)
        build_opener.return_value.open.assert_called_once()
