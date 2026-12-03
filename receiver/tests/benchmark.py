"""Benchmark a decoder and its page parser without SDR or database I/O."""

import argparse
import hashlib
import json
import logging
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('decoder', type=Path)
    parser.add_argument('upstream', type=Path, help='pinned upstream checkout with BCH reference PCM')
    parser.add_argument('--baseline-src', type=Path, help='baseline receiver/src checkout to measure')
    parser.add_argument('--repeats', type=int, default=400)
    args = parser.parse_args()
    candidate_src = Path(__file__).resolve().parents[1] / 'src'
    sys.path.insert(0, str(args.baseline_src or candidate_src))
    flags = ['--json', '-t', 'raw', '-a', 'POCSAG1200', '-a', 'FLEX_NEXT']

    if args.baseline_src:
        flags += ['-a', 'FLEX', '-e', '-u']
        # The baseline parser reads configuration at import time.
        from multimon import MultimonChannel

        class CountOnlyDatabase:
            @staticmethod
            def store_page(**_page):
                return True

        baseline = MultimonChannel('benchmark', [], CountOnlyDatabase())
    else:
        flags += ['--timestamp', '--iso8601', '-p']
        from decoding import parse_record

    logging.disable(logging.CRITICAL)
    samples = args.upstream / 'test' / 'samples' / 'bch_reference'
    gap = bytes(4400)
    burst = gap.join(
        (samples.joinpath('pocsag_clean.raw').read_bytes(), samples.joinpath('flex_clean.raw').read_bytes())
    )
    burst += gap
    audio_seconds = len(burst) * args.repeats / 44100
    digest = hashlib.sha256()
    with tempfile.TemporaryFile() as audio:
        for _ in range(args.repeats):
            audio.write(burst)
            digest.update(burst)
        audio.seek(0)
        before = resource.getrusage(resource.RUSAGE_SELF)
        start = time.monotonic()
        count = 0
        decoder_peak = 0
        with subprocess.Popen([str(args.decoder), *flags, '-'], stdin=audio, stdout=subprocess.PIPE) as decoder:
            status = Path(f'/proc/{decoder.pid}/status')
            for line_number, raw in enumerate(decoder.stdout):
                if line_number % 100 == 0:
                    # wait4 can report RSS inherited from the Python parent before exec.
                    for line in status.read_text().splitlines():
                        if line.startswith('VmHWM:'):
                            decoder_peak = max(decoder_peak, int(line.split()[1]))
                            break
                if args.baseline_src:
                    baseline._handle(raw.decode('utf-8', errors='replace').strip())
                else:
                    count += parse_record(raw)[0] == 'page'
            if decoder.wait():
                raise RuntimeError(f'decoder failed with exit code {decoder.returncode}')
        wall = time.monotonic() - start
    if args.baseline_src:
        count = baseline._pages_decoded

    def usage(scope, initial=None):
        result = resource.getrusage(scope)
        cpu = result.ru_utime + result.ru_stime
        voluntary = result.ru_nvcsw
        involuntary = result.ru_nivcsw
        if initial is not None:
            cpu -= initial.ru_utime + initial.ru_stime
            voluntary -= initial.ru_nvcsw
            involuntary -= initial.ru_nivcsw
        return {
            'cpu_s': round(cpu, 4),
            'peak_rss_kib': result.ru_maxrss,
            'voluntary_switches': voluntary,
            'involuntary_switches': involuntary,
        }

    sys.stdout.write(
        json.dumps(
            {
                'architecture': os.uname().machine,
                'audio_seconds': round(audio_seconds, 3),
                'sha256': digest.hexdigest(),
                'wall_s': round(wall, 4),
                'audio_seconds_per_second': round(audio_seconds / wall, 1),
                'page_rows': count,
                'page_rows_per_second': round(count / wall, 1),
                'decoder': usage(resource.RUSAGE_CHILDREN) | {'peak_rss_kib': decoder_peak or None},
                'parser_harness': usage(resource.RUSAGE_SELF, before),
            }
        )
        + '\n'
    )


if __name__ == '__main__':
    main()
