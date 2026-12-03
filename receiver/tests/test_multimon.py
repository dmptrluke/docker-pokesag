"""Optional executable-level checks using generated test data, never RF recordings."""

import os
import struct
import subprocess
import unittest

from decoding.stream import parse_line

SYNC = 0x7CD215D8
IDLE = 0x7A89C197
RATE = 22050


def codeword(data):
    """POCSAG BCH(31,21), generator 03551 octal, plus even parity."""
    shifted = data << 10
    remainder = shifted
    for bit in range(30, 9, -1):
        if remainder & (1 << bit):
            remainder ^= 0o3551 << (bit - 10)
    word = (shifted | remainder) << 1
    return word | (word.bit_count() & 1)


def address_word(address, function):
    return codeword(((address >> 3) << 2) | function)


def message_word(bits):
    return codeword((1 << 20) | int(bits, 2))


def synthetic_pcm(baud):
    """Build an isolated tone, five-digit numeric page and twenty-character alpha page."""
    numeric_table = '084 2.6]195-3U7['
    numeric_bits = ''.join(f'{numeric_table.index(char):04b}' for char in '12345')
    alpha_bits = ''.join(f'{ord(char):07b}'[::-1] for char in 'SYNTHETIC TEST ALPHA')
    batch = [
        address_word(123456, 1),
        IDLE,
        address_word(123457, 0),
        message_word(numeric_bits),
        IDLE,
        IDLE,
        address_word(123459, 3),
        *(message_word(alpha_bits[i : i + 20]) for i in range(0, len(alpha_bits), 20)),
        IDLE,
        IDLE,
    ]
    assert len(batch) == 16
    words = [SYNC, *batch, SYNC, *([IDLE] * 16)]
    bits = '01' * 288 + ''.join(f'{word:032b}' for word in words)
    positive = struct.pack('=h', 16000)
    negative = struct.pack('=h', -16000)
    pcm = bytearray()
    for index, bit in enumerate(bits):
        start = (index * RATE + baud - 1) // baud
        end = ((index + 1) * RATE + baud - 1) // baud
        pcm.extend((positive if bit == '0' else negative) * (end - start))
    return bytes(pcm)


def run_decoder(command, audio=None):
    result = subprocess.run(command, input=audio, capture_output=True, check=True, timeout=30)
    lines = result.stdout.decode('utf-8').splitlines()
    pages = [parse_line(line) for line in lines]
    if any(page is None for page in pages):
        raise AssertionError(f'Unexpected decoder output: {lines!r}')
    return pages


class MultimonTests(unittest.TestCase):
    def test_bch_known_idle_word(self):
        self.assertEqual(codeword(IDLE >> 11), IDLE)
        self.assertEqual(codeword(SYNC >> 11), SYNC)

    @unittest.skipUnless(os.environ.get('MMNG_BINARY'), 'set MMNG_BINARY to test actual executable')
    def test_pocsag_audio(self):
        for baud in (512, 1200, 2400):
            with self.subTest(baud=baud):
                pages = run_decoder(
                    [os.environ['MMNG_BINARY'], '-t', 'raw', '--json', '-a', f'POCSAG{baud}', '-'],
                    synthetic_pcm(baud),
                )
                self.assertEqual(
                    [(p.baud, p.recipient, p.content_type, p.content) for p in pages],
                    [
                        (baud, '123456', 'tone', ''),
                        (baud, '123457', 'numeric', '12345'),
                        (baud, '123459', 'alpha', 'SYNTHETIC TEST ALPHA'),
                    ],
                )

    @unittest.skipUnless(os.environ.get('MMNG_FLEX_FIXTURE'), 'set MMNG_FLEX_FIXTURE to test C output')
    def test_patched_flex_output(self):
        alpha, unknown = run_decoder([os.environ['MMNG_FLEX_FIXTURE']])
        self.assertEqual((alpha.recipient, alpha.content_type, alpha.content), ('2029568', 'alpha', 'A B'))
        self.assertEqual(alpha.metadata['message'], 'A\nB')
        self.assertEqual(alpha.metadata['group_capcodes'], [1234567, 7654321])
        self.assertEqual(alpha.metadata['fragment'], 0)
        self.assertIs(alpha.metadata['continuation'], True)
        self.assertEqual(alpha.metadata['fragment_flag'], 'F')
        self.assertEqual(unknown.metadata['words'], [0x12345678, 0xABCDEF01])
        self.assertEqual(unknown.content, '12345678 abcdef01')

    @unittest.skipUnless(os.environ.get('MMNG_FLEX_NEXT_FIXTURE'), 'set MMNG_FLEX_NEXT_FIXTURE to test C output')
    def test_patched_flex_next_output(self):
        (page,) = run_decoder([os.environ['MMNG_FLEX_NEXT_FIXTURE']])
        self.assertEqual((page.recipient, page.content_type, page.content), ('2029568', 'alpha', 'A|%'))
        self.assertEqual(page.metadata['group_capcodes'], ['1234567', '7654321'])
        self.assertEqual(page.metadata['fragment_flag'], 'F')


if __name__ == '__main__':
    unittest.main()
