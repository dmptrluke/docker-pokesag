"""Connection retries happen before an insert, never after an uncertain insert."""

import json
import os
import tempfile
import threading
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue
from unittest.mock import Mock, patch


class PersistenceConnectionTest(unittest.TestCase):
    def setUp(self):
        # The receiver loads channel configuration on import.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        path = Path(temp.name) / 'channels.json'
        path.write_text(
            '{"center_freq": 150000000, "channels": [{"name": "test", "offset_hz": 0, "protocols": ["POCSAG1200"]}]}'
        )
        with patch.dict(os.environ, {'CHANNELS_FILE': str(path)}):
            from persistence import Persistence
        self.writer = Persistence(Queue())

    def test_connection_retries_before_insert(self):
        self.writer.finished = Mock()
        self.writer.finished.wait.return_value = False
        db = Mock()
        db.ensure_connected.side_effect = [False, False, True]
        self.assertTrue(self.writer._await_connection(db))
        self.assertEqual(db.ensure_connected.call_count, 3)
        self.assertEqual(self.writer.finished.wait.call_count, 2)
        db.store_page.assert_not_called()

    def test_shutdown_interrupts_reconnect(self):
        self.writer.finished.set()
        db = Mock()
        db.ensure_connected.return_value = False
        self.assertFalse(self.writer._await_connection(db))
        self.assertIsNone(self.writer.pending_since)
        db.store_page.assert_not_called()

    def test_queued_pages_survive_reconnect_and_uncertain_insert_is_not_replayed(self):
        from persistence import config

        writer = self.writer
        db = Mock()
        reconnect_attempted = threading.Event()
        recovered = threading.Event()

        def connect():
            reconnect_attempted.set()
            return recovered.is_set()

        db.ensure_connected.side_effect = connect
        db.store_page.side_effect = [False, True]

        def enqueue(address):
            line = json.dumps(
                {'demod_name': 'POCSAG1200', 'address': address, 'complete': True, 'alpha': 'TEST'}
            ).encode()
            writer.records.put_nowait(('test', datetime.now(UTC), line))

        with (
            patch('persistence.Database', return_value=db),
            patch.object(config, 'MMNG_DUMP_DIR', ''),
            patch.object(config, 'DISCARD_SPAM', False),
        ):
            writer.start()
            try:
                self.assertTrue(writer.ready.wait(2))
                enqueue(101)
                self.assertTrue(reconnect_attempted.wait(2))
                enqueue(102)
                self.assertEqual(writer.records.qsize(), 1)
                db.store_page.assert_not_called()
                recovered.set()
                deadline = time.monotonic() + 5
                while writer.counts['stored'] < 1 and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertEqual(writer.counts['stored'], 1)
                self.assertEqual(writer.counts['db_failed'], 1)
                self.assertEqual([call.args[3] for call in db.store_page.call_args_list], ['101', '102'])
            finally:
                writer.finished.set()
                writer.join(3)
        self.assertFalse(writer.is_alive())
        self.assertIsNone(writer.error)
