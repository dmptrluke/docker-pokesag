"""Receiver checks against gen-ng and the pinned upstream regression samples."""

import json
import os
import select
import subprocess
import tempfile
import unittest
from array import array
from pathlib import Path

from decoding import parse_record

UPSTREAM = os.environ.get('MULTIMON_SOURCE')
DECODER = os.environ.get('MULTIMON', 'multimon-ng')
GENERATOR = os.environ.get('GEN_NG', 'gen-ng')


@unittest.skipUnless(UPSTREAM, 'set MULTIMON_SOURCE to the pinned upstream checkout')
class CorpusTest(unittest.TestCase):
    def setUp(self):
        self.samples = Path(UPSTREAM) / 'test' / 'samples'
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.generated = Path(temporary.name) / 'gen.raw'

    def generate(self, *flags):
        self.generated.unlink(missing_ok=True)
        subprocess.run([GENERATOR, '-t', 'raw', *flags, str(self.generated)], check=True, capture_output=True)
        return self.generated.read_bytes()

    def decode(self, audio, protocol):
        result = subprocess.run(
            [DECODER, '--json', '-p', '-t', 'raw', '-a', protocol, '-'],
            input=audio,
            check=True,
            capture_output=True,
            timeout=20,
        )
        return result.stdout.splitlines()

    def public_pcm(self, sample):
        return subprocess.run(
            ['ffmpeg', '-v', 'error', '-i', str(self.samples / sample), '-ac', '1', '-ar', '22050', '-f', 's16le', '-'],
            check=True,
            capture_output=True,
        ).stdout

    def test_pocsag_all_rates_generated_and_public(self):
        for rate in (512, 1200, 2400):
            protocol = f'POCSAG{rate}'
            with self.subTest(rate=rate):
                generated = self.generate('-P', 'STRUCTURED', '-A', '111111', '-B', str(rate))
                pages = [parse_record(line)[1] for line in self.decode(generated, protocol)]
                self.assertTrue(any(page and page.content == 'STRUCTURED' and page.baud == rate for page in pages))
                public = self.public_pcm(f'POCSAG_sample_-_{rate}_bps.flac')
                self.assertIn('page', [parse_record(line)[0] for line in self.decode(public, protocol)])

    def test_pocsag_numeric_tone_and_partial(self):
        for payload, content_type in (('1234567', 'numeric'), ('', 'tone')):
            generated = self.generate('-P', payload, '-B', '1200', '-A', '111111', '-N')
            pages = [parse_record(line)[1] for line in self.decode(generated, 'POCSAG1200')]
            self.assertTrue(
                any(page and page.content == payload and page.content_type == content_type for page in pages)
            )

        generated = self.generate('-P', 'A LONG PAGE WITH MORE THAN ONE CODEWORD', '-A', '123456', '-B', '1200')
        # Keep the preamble, address and first few words, then force loss of BCH sync.
        cut = round(770 * 22050 / 1200) * 2
        corruption = array(
            'h',
            (12000 if (0x01234567 >> (31 - (sample * 1200 // 22050) % 32)) & 1 else -12000 for sample in range(1600)),
        )
        lines = self.decode(generated[:cut] + corruption.tobytes(), 'POCSAG1200')
        self.assertEqual([parse_record(line)[0] for line in lines], ['incomplete'])
        self.assertEqual(json.loads(lines[0])['address'], 123456)

    def test_corrected_pocsag_words_and_polarity(self):
        for polarity in ('', 'inv_'):
            for errors in (1, 2):
                with self.subTest(polarity=polarity, errors=errors):
                    audio = (self.samples / 'bch_reference' / f'pocsag_{polarity}{errors}bit.raw').read_bytes()
                    pages = [parse_record(line)[1] for line in self.decode(audio, 'POCSAG1200')]
                    self.assertTrue(any(page and f'{errors}BIT' in page.content for page in pages))

    def test_flex_generated_pages_and_retransmissions(self):
        generated = self.generate('-f', 'FLEX_NEXT test', '-F', '777777')
        lines = self.decode((generated + bytes(4400)) * 3, 'FLEX_NEXT')
        pages = [page for line in lines if (page := parse_record(line)[1])]
        self.assertEqual([page.content for page in pages], ['FLEX_NEXT test'] * 3)
        self.assertEqual([page.metadata.get('retransmission') for page in pages], [None, 'duplicate', 'duplicate'])

    def test_flex_json_preserves_literal_text(self):
        payload = 'BATTERY 50%\n' + r'C:\new' + '\tEND'
        generated = self.generate('-f', payload, '-F', '777777')
        pages = [page for line in self.decode(generated, 'FLEX_NEXT') if (page := parse_record(line)[1])]
        expected = r'BATTERY 50% C:\new END'
        self.assertTrue(
            any(page.content == expected and page.metadata.get('decoder_text') == payload for page in pages)
        )

    def test_public_flex_fragments_groups_and_network(self):
        audio = self.public_pcm('FLEX_1600_2fsk_P2000_proef_alarm.flac')
        lines = self.decode(audio, 'FLEX_NEXT')
        records = [parse_record(line) for line in lines]
        kinds = {kind for kind, _ in records}
        self.assertTrue({'fragment', 'diagnostic', 'network', 'page'} <= kinds)
        pages = [page for _, page in records if page]
        previously_accepted = [
            page
            for page in pages
            if not any(
                page.metadata.get(flag)
                for flag in ('frag_seq_error', 'reassembly_truncated', 'body_truncated', 'uncorrectable_body_words')
            )
        ]
        self.assertEqual(len(previously_accepted), 35)
        self.assertTrue(any(page.metadata.get('group_capcodes') == [1420033, 1420999] for page in pages))
        self.assertTrue(any(page.metadata.get('fragment') == 'reassembled' for page in pages))
        self.assertIn('biw_date', {json.loads(line).get('msg_type') for line in lines})

    def test_flex_and_pocsag_tone_flush_before_eof(self):
        cases = (
            ('FLEX_NEXT', ('-f', 'FLEX_NOW', '-F', '777777'), 'FLEX_NOW'),
            ('POCSAG1200', ('-P', '', '-A', '111111'), ''),
        )
        for protocol, args, content in cases:
            with self.subTest(protocol=protocol):
                audio = self.generate(*args)
                with subprocess.Popen(
                    [DECODER, '--json', '-t', 'raw', '-a', protocol, '-'],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                ) as process:
                    try:
                        process.stdin.write(audio)
                        process.stdin.flush()
                        self.assertTrue(select.select([process.stdout], [], [], 2)[0])
                        kind, page = parse_record(process.stdout.readline())
                        self.assertEqual(kind, 'page')
                        self.assertEqual(page.content, content)
                    finally:
                        process.kill()
