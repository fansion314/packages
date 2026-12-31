"""The read-only discovery result can only be reused with identical state."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import repository


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.context = ('a'*40, 'b'*32, {'packages': []}, {'pending': ''})
        self.records = [{'name': 'foo', 'version': '1-1'}]
        self.candidate = repository.snapshot_inputs(self.records)[1]
        self.payload = repository.probe_result(*self.context, self.records, self.candidate)

    def test_immutable_probe_handoff(self):
        self.assertEqual(repository.use_probe(self.payload, *self.context), self.records)
        for i, change in enumerate(['c'*40, 'd'*32, None, {'pending': 'a'*32}]):
            context = list(self.context)
            context[i] = change
            with self.subTest(position=i):
                self.assertIsNone(repository.use_probe(self.payload, *context))
        with patch.object(repository.time, 'time', return_value=json.loads(self.payload)['time']+901):
            self.assertIsNone(repository.use_probe(self.payload, *self.context))

    def test_integrity_error_stops_the_snapshot(self):
        with self.assertRaisesRegex(ValueError, 'probe candidate'):
            repository.use_probe(self.payload.replace('foo', 'bar'), *self.context)

    def test_oversize_or_absent_handoff_repeats_discovery(self):
        self.assertEqual(repository.probe_result(*self.context, ['x'*65536], self.candidate), '')
        self.assertIsNone(repository.use_probe('', *self.context))
