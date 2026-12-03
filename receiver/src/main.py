#!/usr/bin/env python3
"""Run the receiver. A decoder, reader or radio failure terminates the receiver."""

import contextlib
import os
import signal
import threading
import time
from pathlib import Path
from queue import Queue

import config
from multimon import SAMPLE_TIMEOUT, MultimonChannel
from persistence import Persistence
from radio import PagerFlowgraph

log = config.log
RECORD_QUEUE_SIZE = 512
STARTUP_TIMEOUT = 300  # Includes existing schema migrations.
SHUTDOWN_TIMEOUT = 8
PERSISTENCE_TIMEOUT = 20
HEARTBEAT_INTERVAL = 10


def _watchdog(timeout, channels):
    """Bound startup/shutdown even if a library call fails to return."""

    def abort():
        for channel in channels:
            if channel.process is not None:
                with contextlib.suppress(OSError):
                    channel.process.kill()
        os._exit(1)

    timer = threading.Timer(timeout, abort)
    timer.daemon = True
    timer.start()
    return timer


def _stop_decoders(channels):
    """Close PCM after the flowgraph stops. Give all decoders one shared EOF window."""
    active = [channel for channel in channels if channel.process is not None]
    for channel in active:
        channel.process.stdin.close()

    deadline = time.monotonic() + 1
    while any(channel.process.poll() is None for channel in active) and time.monotonic() < deadline:
        time.sleep(0.05)
    for channel in active:
        if channel.process.poll() is None:
            log.warning('Killing decoder that did not exit after EOF [%s]', channel.name)
            channel.process.kill()
    for channel in active:
        channel.process.wait()
        if channel.reader is not None and channel.reader.ident is not None:
            channel.reader.join()
        channel.process.stdout.close()


def _report(channels, writer):
    overflows = [(channel.name, channel.overflows) for channel in channels if channel.overflows]
    counts = dict(writer.counts)
    report = log.warning if overflows or counts.get('malformed') or counts.get('unsupported') else log.info
    report('Decoder records %s, queue pending=%d, overflow=%s', counts, writer.records.qsize(), overflows)


def _await_database(writer, stop_requested):
    while not stop_requested():
        if writer.ready.wait(0.2):
            return not stop_requested()
        if not writer.is_alive():
            raise RuntimeError('persistence startup failed') from writer.error
    return False


def _monitor(stop_requested, heartbeat, channels, writer, radio_thread, radio_started, startup):
    """Check all owners before updating the heartbeat or reporting counters."""
    next_heartbeat = time.monotonic()
    next_stats = next_heartbeat
    first_audio_deadline = None
    while not stop_requested():
        if not radio_thread.is_alive():
            raise RuntimeError('radio flowgraph stopped unexpectedly')
        if not writer.is_alive():
            raise RuntimeError('persistence worker stopped unexpectedly') from writer.error
        now = time.monotonic()
        pending_since = writer.pending_since
        if pending_since is not None and now - pending_since >= PERSISTENCE_TIMEOUT:
            raise RuntimeError('persistence worker stalled')

        for channel in channels:
            channel.check()
        if radio_started.is_set():
            if first_audio_deadline is None:
                first_audio_deadline = now + SAMPLE_TIMEOUT
            silent = [channel.name for channel in channels if channel.last_audio is None]
            if not silent:
                startup.cancel()
                if now >= next_heartbeat:
                    heartbeat.write_text(str(time.time()))
                    next_heartbeat = now + HEARTBEAT_INTERVAL
                if now >= next_stats:
                    _report(channels, writer)
                    next_stats = now + 60
            elif now >= first_audio_deadline:
                raise RuntimeError(f'no initial audio for channels {silent}')
        time.sleep(0.2)


def run_receiver(stop_requested):
    """Start one decoder per channel and publish a heartbeat only while samples are flowing."""
    stopping = threading.Event()
    heartbeat = Path(config.HEARTBEAT_FILE)
    heartbeat.unlink(missing_ok=True)

    records = Queue(maxsize=RECORD_QUEUE_SIZE)
    writer = Persistence(records)
    channels = [MultimonChannel(cfg['name'], cfg['protocols'], records) for cfg in config.CHANNELS]
    radio = None
    radio_thread = None
    radio_started = threading.Event()
    radio_error = None

    def receive():
        nonlocal radio, radio_error
        try:
            radio = PagerFlowgraph(channels, stopping)
            if not stopping.is_set():
                radio.start()
                radio_started.set()
                radio.wait()
        except Exception as exc:
            radio_error = exc

    log.info('PokeSAG starting with %d channels (startup limit %ds)', len(channels), STARTUP_TIMEOUT)
    startup = _watchdog(STARTUP_TIMEOUT, channels)
    try:
        writer.start()
        if not _await_database(writer, stop_requested):
            return
        for channel in channels:
            if stop_requested():
                return
            channel.start()

        radio_thread = threading.Thread(target=receive, name='radio', daemon=True)
        radio_thread.start()
        try:
            _monitor(stop_requested, heartbeat, channels, writer, radio_thread, radio_started, startup)
        except RuntimeError:
            if radio_error is not None:
                raise RuntimeError('radio flowgraph failed') from radio_error
            raise
    finally:
        startup.cancel()
        stopping.set()
        shutdown = _watchdog(SHUTDOWN_TIMEOUT, channels)
        log.info('PokeSAG stopping (shutdown limit %ds)', SHUTDOWN_TIMEOUT)
        try:
            heartbeat.unlink(missing_ok=True)
            try:
                if radio_thread is not None and radio_thread.ident is not None:
                    # A signal during hardware initialization can arrive before start returns.
                    while radio_thread.is_alive() and not radio_started.wait(0.1):
                        pass
                    if radio_started.is_set():
                        radio.stop()
                    radio_thread.join()
            finally:
                _stop_decoders(channels)
        finally:
            writer.finished.set()
            if writer.ident is not None:
                writer.join(timeout=2)
            _report(channels, writer)
            shutdown.cancel()
        if writer.is_alive():
            raise RuntimeError('persistence drain timed out; queued records may be lost')
        if writer.error is not None:
            raise RuntimeError('persistence failed') from writer.error


def main():
    requested = False

    def stop(_signum, _frame):
        nonlocal requested
        requested = True

    def stop_requested():
        return requested

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        run_receiver(stop_requested)
    except Exception:
        log.exception('Fatal receiver failure')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
