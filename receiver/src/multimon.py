"""One PCM input pipe and one bounded JSON-lines reader per multimon-ng child."""

import os
import select
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime
from queue import Full, Queue

MAX_RECORD_BYTES = 64 * 1024
SAMPLE_TIMEOUT = 5


class MultimonChannel:
    """Own a decoder and its pipes. The flowgraph is the sole PCM writer."""

    def __init__(self, name: str, protocols: list[str], records: Queue):
        self.name = name
        self.protocols = protocols
        self.records = records
        self.process = None
        self.reader = None
        self.reader_error = None
        self.audio_error = None
        self.last_audio = None
        self.overflows = 0

    def start(self):
        args = [flag for protocol in self.protocols for flag in ('-a', protocol)]
        executable = shutil.which('multimon-ng')
        if executable is None:
            raise FileNotFoundError('multimon-ng not found on PATH')
        self.process = subprocess.Popen(
            [executable, '-t', 'raw', '--json', '--timestamp', '--iso8601', '-p', *args, '-'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        os.set_blocking(self.process.stdin.fileno(), False)
        self.reader = threading.Thread(target=self._read_stdout, name=f'decoder-{self.name}', daemon=True)
        self.reader.start()

    def _read_stdout(self):
        """Drain stdout even when persistence is busy. Drop and count newest records on overflow."""
        try:
            stream = self.process.stdout
            while line := stream.readline(MAX_RECORD_BYTES + 1):
                if len(line) > MAX_RECORD_BYTES or not line.endswith(b'\n'):
                    raise ValueError('decoder produced an oversized or unterminated record')
                try:
                    self.records.put_nowait((self.name, datetime.now(UTC), line))
                except Full:
                    self.overflows += 1
        except Exception as exc:
            self.reader_error = exc

    def write_audio(self, samples, stopping: threading.Event):
        """Write whole PCM samples with a deadline. Cancellation wakes blocked writes within 100 ms."""
        fd = self.process.stdin.fileno()
        audio = memoryview(samples).cast('B')
        offset = 0
        deadline = time.monotonic() + SAMPLE_TIMEOUT
        while offset < len(audio) and not stopping.is_set():
            try:
                # A PIPE_BUF-sized write is atomic, so a short write cannot split a sample.
                size = os.write(fd, audio[offset : offset + select.PIPE_BUF])
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('decoder stopped reading audio') from None
                select.select([], [fd], [], min(0.1, remaining))
            else:
                offset += size
                self.last_audio = time.monotonic()
                deadline = self.last_audio + SAMPLE_TIMEOUT
        return offset // 2

    def check(self):
        """Raise on child termination or loss of either audio or record consumption."""
        status = self.process.poll()
        if status is not None:
            raise RuntimeError(f'{self.name}: decoder exited with status {status}')
        if not self.reader.is_alive():
            raise RuntimeError(f'{self.name}: decoder stdout reader stopped') from self.reader_error
        if self.audio_error is not None:
            raise RuntimeError(f'{self.name}: decoder audio sink failed') from self.audio_error
        if self.last_audio is not None and time.monotonic() - self.last_audio >= SAMPLE_TIMEOUT:
            raise RuntimeError(f'{self.name}: no decoder audio progress for {SAMPLE_TIMEOUT} seconds')
