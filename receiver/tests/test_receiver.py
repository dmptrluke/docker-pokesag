"""Opt-in receiver integration against an isolated PostgreSQL database and GNU Radio."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from array import array
from pathlib import Path


def receive_test_audio():
    from gnuradio import blocks, gr

    import main
    from radio import DecoderSink

    class SampleFlowgraph(gr.top_block):
        def __init__(self, channels, stopping):
            super().__init__('receiver integration')
            if os.environ.get('TEST_STALL_STARTUP'):
                time.sleep(30)
            self.sinks = []
            fixtures = Path(os.environ['MULTIMON_SOURCE']) / 'test' / 'samples' / 'bch_reference'
            for channel, fixture in zip(channels, ('pocsag_clean.raw', 'flex_clean.raw'), strict=True):
                samples = array('h')
                samples.frombytes((fixtures / fixture).read_bytes() + bytes(4400))
                source = blocks.vector_source_s(samples, True)
                throttle = blocks.throttle(gr.sizeof_short, 44100)
                sink = DecoderSink(channel, stopping)
                self.sinks.append(sink)
                self.connect(source, throttle, sink)

            Path(os.environ['DECODER_PID_FILE']).write_text(str(channels[0].process.pid))

    if os.environ.get('TEST_STALL_STARTUP'):
        main.STARTUP_TIMEOUT = 1
    main.config.HEARTBEAT_FILE = os.environ['TEST_HEARTBEAT']
    main.PagerFlowgraph = SampleFlowgraph
    return main.main()


@unittest.skipUnless(os.environ.get('POKESAG_INTEGRATION') == '1', 'requires an isolated database and GNU Radio')
class ReceiverTest(unittest.TestCase):
    def setUp(self):
        import psycopg

        self.conn = psycopg.connect(
            host=os.environ['DB_HOST'],
            port=int(os.environ.get('DB_PORT', 5432)),
            dbname=os.environ.get('DB_NAME', 'pokesag'),
            user=os.environ.get('DB_USER', 'pokesag'),
            password=os.environ['DB_PASS'],
            autocommit=True,
        )
        self.addCleanup(self.conn.close)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.appname = f'pokesag-test-{self.dir.name}'
        self.heartbeat = self.dir / 'heartbeat'
        self.decoder_pid = self.dir / 'decoder-pid'
        config_path = self.dir / 'channels.json'
        config_path.write_text(
            json.dumps(
                {
                    'center_freq': 150_000_000,
                    'channels': [
                        {'name': self.appname + '-pocsag', 'protocols': ['POCSAG1200'], 'offset_hz': 0},
                        {'name': self.appname + '-flex', 'protocols': ['FLEX', 'FLEX_NEXT'], 'offset_hz': 30000},
                    ],
                }
            )
        )
        self.env = os.environ | {
            'CHANNELS_FILE': str(config_path),
            'PGAPPNAME': self.appname,
            'TEST_HEARTBEAT': str(self.heartbeat),
            'DECODER_PID_FILE': str(self.decoder_pid),
        }

    def start(self, *, expect_heartbeat=True):
        log_file = (self.dir / 'receiver.log').open('wb')
        self.addCleanup(log_file.close)
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), '--receive'],
            env=self.env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        self.addCleanup(self.kill, process)
        if expect_heartbeat:
            self.until(self.heartbeat.exists, process)
        return process

    @staticmethod
    def kill(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=9)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)

    def until(self, predicate, process, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return
            if process.poll() is not None:
                break
            time.sleep(0.1)
        self.fail((self.dir / 'receiver.log').read_text())

    def page_count(self):
        return self.conn.execute('SELECT count(*) FROM pages WHERE channel LIKE %s', (self.appname + '-%',)).fetchone()[
            0
        ]

    def test_two_channels_database_interruption_and_restart(self):
        process = self.start()

        def both_channels():
            values = self.conn.execute(
                """SELECT DISTINCT protocol, baud, recipient, content, metadata->>'demod_name'
                   FROM pages WHERE channel LIKE %s""",
                (self.appname + '-%',),
            ).fetchall()
            return ('POCSAG', 1200, '111111', 'POCSAG_REF_CLEAN', 'POCSAG1200') in values and (
                'FLEX',
                1600,
                '123456',
                'FLEX_REF_CLEAN',
                'FLEX_NEXT',
            ) in values

        self.until(both_channels, process)
        rows = self.page_count()
        killed = self.conn.execute(
            'SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = %s',
            (self.appname,),
        ).fetchall()
        self.assertEqual(killed, [(True,)])
        self.until(lambda: self.page_count() > rows + 2, process)
        process.terminate()
        self.assertEqual(process.wait(timeout=9), 0)
        log = (self.dir / 'receiver.log').read_text()
        self.assertIn("'db_failed':", log)
        self.assertFalse(self.heartbeat.exists())

        rows = self.page_count()
        restarted = self.start()
        self.until(lambda: self.page_count() > rows, restarted)
        restarted.terminate()
        self.assertEqual(restarted.wait(timeout=9), 0)

    def test_child_exit_is_fatal(self):
        process = self.start()
        os.kill(int(self.decoder_pid.read_text()), signal.SIGKILL)
        self.assertEqual(process.wait(timeout=9), 1)
        self.assertRegex(
            (self.dir / 'receiver.log').read_text(),
            r'decoder (exited with status|stdout reader stopped)',
        )
        self.assertFalse(self.heartbeat.exists())

    def test_hardware_initialization_stall_exits_without_heartbeat(self):
        self.env['TEST_STALL_STARTUP'] = '1'
        started = time.monotonic()
        process = self.start(expect_heartbeat=False)
        self.assertEqual(process.wait(timeout=5), 1)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(self.heartbeat.exists())

    def test_sigterm_can_stop_flowgraph_with_blocked_pipe(self):
        process = self.start()
        os.kill(int(self.decoder_pid.read_text()), signal.SIGSTOP)
        time.sleep(0.4)
        started = time.monotonic()
        process.terminate()
        self.assertEqual(process.wait(timeout=9), 0)
        self.assertLess(time.monotonic() - started, 8)
        self.assertIn('Killing decoder that did not exit after EOF', (self.dir / 'receiver.log').read_text())
        self.assertFalse(self.heartbeat.exists())


if __name__ == '__main__':
    if sys.argv[1:] == ['--receive']:
        raise SystemExit(receive_test_audio())
    unittest.main()
