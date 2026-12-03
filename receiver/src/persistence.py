"""Consume decoder records and own all database and optional capture I/O."""

import logging
import threading
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from queue import Empty, Queue
from urllib.parse import quote

import config
from db.database import Database
from decoding import parse_record
from util import is_spam

log = logging.getLogger('pokesag')
DB_CONNECT_WINDOW = 30


class Persistence(threading.Thread):
    def __init__(self, records: Queue):
        super().__init__(name='persistence', daemon=True)
        self.records = records
        self.ready = threading.Event()
        self.finished = threading.Event()
        self.error = None
        self.pending_since = None
        self.counts = Counter()

    def _await_connection(self, db):
        """Retain the current page during reconnects, without replaying an insert."""
        while True:
            self.pending_since = time.monotonic()
            connected = db.ensure_connected()
            if connected:
                return True
            self.pending_since = None
            if self.finished.wait(2):
                return False

    def _connect_at_startup(self, db):
        deadline = time.monotonic() + DB_CONNECT_WINDOW
        while not self.finished.is_set():
            try:
                db.connect()
            except Exception as exc:
                if time.monotonic() >= deadline:
                    raise RuntimeError('database startup connection timed out') from exc
                log.warning('Waiting for database: %s', exc)
                self.finished.wait(2)
            else:
                break
        return not self.finished.is_set()

    def run(self):
        db = Database()
        try:
            if not self._connect_at_startup(db):
                return

            db.run_migrations()
            db.create_tables()
            db.prepare_inserts()

            with ExitStack() as files:
                dumps = {}
                if config.MMNG_DUMP_DIR:
                    dump_dir = Path(config.MMNG_DUMP_DIR)
                    dump_dir.mkdir(parents=True, exist_ok=True)
                    for channel in config.CHANNELS:
                        name = channel['name']
                        path = dump_dir / f'mmng-{quote(name, safe="")}.jsonl'
                        dumps[name] = files.enter_context(path.open('ab'))
                self.ready.set()
                while True:
                    try:
                        channel, received, line = self.records.get(timeout=0.1)
                    except Empty:
                        if self.finished.is_set():
                            return
                        continue

                    self.pending_since = time.monotonic()
                    if channel in dumps:
                        dumps[channel].write(line)
                        dumps[channel].flush()
                    kind, page = parse_record(line)
                    if page is None:
                        self.counts[kind] += 1
                    elif config.DISCARD_SPAM and is_spam(page.content, page.content_type):
                        self.counts['spam'] += 1
                    else:
                        if not self._await_connection(db):
                            self.counts['db_failed'] += 1
                            return
                        stored = db.store_page(
                            channel,
                            page.protocol,
                            page.baud,
                            page.recipient,
                            page.content,
                            page.content_type,
                            page.metadata,
                            received,
                        )
                        self.counts['stored' if stored else 'db_failed'] += 1
                    self.pending_since = None
        except Exception as exc:
            self.error = exc
        finally:
            db.close()
