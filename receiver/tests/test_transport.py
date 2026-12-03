import os
import subprocess
import tempfile
import threading
import time
import unittest
from array import array
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from multimon import MultimonChannel


class DecoderPipesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.bin = Path(self.temp.name) / 'multimon-ng'

    def decoder(self, code, *, queue_size=1):
        self.bin.write_text('#!/usr/bin/env python3\n' + code)
        self.bin.chmod(0o700)
        channel = MultimonChannel('test', ['POCSAG1200'], Queue(maxsize=queue_size))
        with patch.dict(os.environ, {'PATH': f'{self.temp.name}:{os.environ["PATH"]}'}):
            channel.start()
        self.addCleanup(self.close_decoder, channel)
        return channel

    def close_decoder(self, channel):
        if channel.process.poll() is None:
            channel.process.kill()
        channel.process.wait(timeout=2)
        channel.reader.join(timeout=2)
        channel.process.stdin.close()
        channel.process.stdout.close()

    def test_overflow_drops_newest_without_stopping_reader(self):
        channel = self.decoder('import time\nfor n in range(100): print(n, flush=True)\ntime.sleep(30)\n')
        deadline = time.monotonic() + 2
        while channel.overflows < 99 and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(channel.overflows, 99)
        self.assertEqual(channel.records.get_nowait()[2], b'0\n')
        channel.check()

    def test_detects_unexpected_successful_process_exit(self):
        channel = self.decoder('pass\n')
        channel.process.wait(timeout=2)
        with self.assertRaisesRegex(RuntimeError, 'exited with status 0'):
            channel.check()

    def test_reader_failure_is_fatal_while_child_is_alive(self):
        channel = self.decoder("import time\nprint('x' * 65536, flush=True)\ntime.sleep(30)\n")
        channel.reader.join(timeout=2)
        with self.assertRaisesRegex(RuntimeError, 'reader stopped') as report:
            channel.check()
        self.assertIsInstance(report.exception.__cause__, ValueError)

    def test_injected_reader_io_failure(self):
        channel = MultimonChannel('test', ['POCSAG1200'], Queue())
        channel.process = unittest.mock.Mock(spec=subprocess.Popen)
        channel.process.poll.return_value = None
        channel.process.stdout = unittest.mock.Mock()
        channel.process.stdout.readline.side_effect = OSError('reader failure')
        channel.reader = threading.Thread(target=channel._read_stdout)
        channel.reader.start()
        channel.reader.join(timeout=2)
        with self.assertRaisesRegex(RuntimeError, 'reader stopped') as report:
            channel.check()
        self.assertIsInstance(report.exception.__cause__, OSError)

    def test_blocked_write_has_deadline(self):
        channel = self.decoder('import time\ntime.sleep(30)\n')
        with patch('multimon.SAMPLE_TIMEOUT', 0.2), self.assertRaisesRegex(TimeoutError, 'stopped reading'):
            channel.write_audio(array('h', [0]) * 100_000, threading.Event())

    def test_blocked_write_is_cancellable(self):
        channel = self.decoder('import time\ntime.sleep(30)\n')
        stopping = threading.Event()
        cancel = threading.Timer(0.1, stopping.set)
        cancel.start()
        started = time.monotonic()
        consumed = channel.write_audio(array('h', [0]) * 100_000, stopping)
        self.assertLess(time.monotonic() - started, 1)
        self.assertLess(consumed, 100_000)

    def test_stale_sample_flow_even_with_healthy_child(self):
        channel = self.decoder('import time\ntime.sleep(30)\n')
        channel.last_audio = time.monotonic() - 10
        with self.assertRaisesRegex(RuntimeError, 'no decoder audio progress'):
            channel.check()
