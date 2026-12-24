import runpy
import sys
import unittest
from unittest.mock import MagicMock, patch
from prometheus_client import CollectorRegistry, generate_latest


class ScrapeTest(unittest.TestCase):
    def test_scrape(self):
        client = MagicMock()
        with patch.dict(sys.modules, {'confluent': client, 'confluent.client': client.client}):
            app = runpy.run_path('v1/confluent_exporter')
        calls = []

        def read(path):
            calls.append(path)
            if 'attributes' in path:
                return [{'custom.labels.rack': {'value': 'r16'}}]
            if 'health' in path:
                return [{'databynode': {'a': {'health': {'value': 'warning'}},
                                        'b': {'error': '501'}}},
                        {'databynode': {'a': {'sensors': []}}}]
            return [{'databynode': {'a': {'sensors': [{'value': 0}]},
                                    'b': {'sensors': [{'value': 24.5}]}}}]

        client.client.Command.return_value.read.side_effect = read
        for labels in [[], ['rack']]:
            calls.clear()
            app['sensors'].clear()
            app['parse_config_file']({'groups': [{'name': 'all', 'sensors':
                                     ['health', 'total_power']}], 'labels': labels}, '')
            registry = CollectorRegistry(auto_describe=True)
            registry.register(app['CustomCollector']())
            self.assertFalse(calls)
            result = generate_latest(registry).decode()
            self.assertEqual(len(calls), 4 if labels else 2)
            self.assertEqual(result.count('total_power_watts{'), 2)
            self.assertEqual(result.count('health{'), 2)
            self.assertIn('} 0.0', result)
            self.assertIn('state="error"} 3.0', result)
            self.assertEqual(result.count('rack="r16"'), 4 if labels else 0)
