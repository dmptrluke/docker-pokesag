"""Postgres operations for the receiver's single persistence worker."""

import json
import logging
import time
from datetime import datetime

import psycopg

import config
from db.migrations import run_migrations as _run_migrations
from db.schema import create_tables as _create_tables

log = logging.getLogger('pokesag')


class Database:
    def __init__(self):
        self._conn = None
        self._next_connect = 0.0

    def connect(self, *, for_inserts=False):
        self._conn = psycopg.connect(
            host=config.DB_HOST,
            port=config.DB_PORT,
            dbname=config.DB_NAME,
            user=config.DB_USER,
            password=config.DB_PASS,
            connect_timeout=3,
            options='-c statement_timeout=10000' if for_inserts else None,
            autocommit=True,
        )

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def create_tables(self):
        _create_tables(self._conn)
        log.info('Database tables ready.')

    def run_migrations(self):
        _run_migrations(self._conn)

    def prepare_inserts(self):
        self._conn.execute('SET statement_timeout = 10000')

    def store_page(
        self,
        channel: str,
        protocol: str,
        baud: int | None,
        recipient: str,
        content: str,
        content_type: str | None,
        metadata: dict,
        rx_date: datetime,
    ) -> bool:
        """Try an insert once. A lost connection can leave its commit status unknown."""
        try:
            if self._conn is None or self._conn.closed:
                if time.monotonic() < self._next_connect:
                    return False
                self._next_connect = time.monotonic() + 2
                self.connect(for_inserts=True)
            self._conn.execute(
                """INSERT INTO pages
                   (rx_date, channel, protocol, baud, recipient, content, content_type, metadata)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                (rx_date, channel, protocol, baud, recipient, content, content_type, json.dumps(metadata)),
            )
        except psycopg.Error as exc:
            # PostgreSQL error details can contain decoded page content.
            log.warning('Page insert or connection failed (%s, SQLSTATE %s)', type(exc).__name__, exc.sqlstate)
            if self._conn is None or self._conn.closed:
                self._next_connect = time.monotonic() + 2
            return False
        return True
