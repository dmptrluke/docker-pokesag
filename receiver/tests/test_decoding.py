"""Synthetic records derived from upstream 1.4.1 printf/cJSON contracts.

No live pager messages are used. See docs/decoder-contracts.md.
"""

import json
import unittest

from decoding.stream import parse_line


class DecoderTests(unittest.TestCase):
    def assert_record(self, line, expected, metadata=None):
        page = parse_line(line)
        self.assertIsNotNone(page, line)
        self.assertEqual((page.protocol, page.baud, page.recipient, page.content_type, page.content), expected)
        self.assertEqual(page.metadata['raw_line'], line)
        for key, value in (metadata or {}).items():
            self.assertEqual(page.metadata[key], value)

    def test_pocsag_json(self):
        for baud in (512, 1200, 2400):
            for kind, payload, content in (
                ('alpha', 'ABC<ETX>DEF', 'ABC DEF'),
                ('numeric', '123 45', '123 45'),
                ('skyper', 'TEST', 'TEST'),
                ('alpha', '', ''),
            ):
                with self.subTest(baud=baud, kind=kind, payload=payload):
                    line = json.dumps({'demod_name': f'POCSAG{baud}', 'address': 123456, 'function': 2, kind: payload})
                    self.assert_record(line, ('POCSAG', baud, '123456', kind, content), {kind: payload, 'function': 2})

    def test_pocsag_tone_and_partial(self):
        self.assert_record(
            '{"demod_name":"POCSAG512","address":0,"function":0}',
            ('POCSAG', 512, '0', 'tone', ''),
        )
        self.assert_record(
            '{"demod_name":"POCSAG1200","address":null,"function":null,"alpha":"TEST"}',
            ('POCSAG', 1200, '', 'alpha', 'TEST'),
            {'partial': True},
        )

    def test_pocsag_text(self):
        for kind in ('Alpha', 'Numeric', 'Skyper'):
            with self.subTest(kind=kind):
                self.assert_record(
                    f'POCSAG1200: Address:  123456  Function: 2  {kind}:   TEST',
                    ('POCSAG', 1200, '123456', kind.lower(), 'TEST'),
                )
        self.assert_record(
            'POCSAG512: Address:       0  Function: 0 ',
            ('POCSAG', 512, '0', 'tone', ''),
        )

    def test_flex_json(self):
        base = {
            'timestamp': '2026-01-01 00:00:00',
            'sync_baud': 1600,
            'sync_level': 2,
            'phase_number': 'A',
            'cycle_number': 1,
            'frame_number': 23,
            'capcode': 1234567,
        }
        cases = (
            ('flex_alphanumeric', {'message': 'A|B', 'fragment_flag': 'F', 'group_capcodes': [123]}, 'alpha', 'A|B'),
            ('flex_numeric', {'message': '123'}, 'numeric', '123'),
            ('flex_tone_only', {}, 'tone', ''),
            ('flex_tone_only', {'tone': '123', 'tone_long': '45678'}, 'tone', '12345678'),
            (
                'flex_unknown',
                {'message': '12345678 abcdef01', 'words': [305419896, 2882400001]},
                'unknown',
                '12345678 abcdef01',
            ),
        )
        for demod, fields, kind, content in cases:
            with self.subTest(demod=demod, fields=fields):
                self.assert_record(
                    json.dumps({**base, **fields, 'demod_name': demod}),
                    ('FLEX', 1600, '1234567', kind, content),
                    {**base, **fields},
                )

    def test_flex_next_alpha(self):
        self.assert_record(
            'FLEX_NEXT|1600/2|01.023.A|0001234567|SS|5|ALN|3.0.K|100%% | literal',
            ('FLEX', 1600, '1234567', 'alpha', '100% | literal'),
            {'fragment': 3, 'continuation': False, 'fragment_flag': 'K', 'demod_name': 'FLEX_NEXT'},
        )

    def test_flex_next_groups(self):
        prefix = 'FLEX_NEXT|3200/4|01.023.B|0002029568|SG|5|ALN|0.1.F|'
        self.assert_record(
            prefix + 'GROUP_COUNT=2|0001234567|0007654321|0001111111|payload',
            ('FLEX', 3200, '2029568', 'alpha', '0001111111|payload'),
            {'group_capcodes': ['1234567', '7654321'], 'continuation': True},
        )
        self.assert_record(
            prefix + '0001234567|message',
            ('FLEX', 3200, '2029568', 'alpha', 'message'),
            {'group_capcodes': ['1234567'], 'group_boundary_ambiguous': True},
        )

    def test_flex_next_other_types(self):
        for token, kind, payload in (
            ('NUM', 'numeric', '123'),
            ('TON', 'tone', ''),
            ('TON', 'tone', '456'),
            ('BIN', 'binary', '12345678 abcdef01'),
            ('UNK', 'unknown', 'deadbeef'),
        ):
            with self.subTest(token=token, payload=payload):
                self.assert_record(
                    f'FLEX_NEXT|3200/4|15.127.D|4297068542|LS|2|{token}|{payload}',
                    ('FLEX', 3200, '4297068542', kind, payload),
                    {'address_type': 'L', 'frame_number': 127, 'page_type': 2},
                )

    def test_legacy_flex_text(self):
        for line, kind, content in (
            ('FLEX|2026-01-01 00:00:00|1600/2/K/A|01.023|001234567 007654321|ALN|A|B', 'alpha', 'A|B'),
            ('FLEX|1600/2/A|01.023|[001234567]|NUM 123', 'numeric', '123'),
            ('FLEX: 2026-01-01 00:00:00 1600/2/A 01.023 [001234567] TON 456', 'tone', '456'),
            ('FLEX|1600/2/A|01.023|[001234567]|UNK deadbeef', 'unknown', 'deadbeef'),
        ):
            self.assert_record(line, ('FLEX', 1600, '1234567', kind, content))

    def test_malformed_and_diagnostics(self):
        for line in (
            'Enabled demodulators: POCSAG512',
            'FLEX_NEXT: Synchronisation Lost',
            '[]',
            'null',
            '{"demod_name":null}',
            '{"demod_name":"POCSAG512","address":123,"function":0,"numeric":7}',
            '{"demod_name":"POCSAG512","address":-1,"function":0}',
            '{"demod_name":"POCSAG512","address":123,"function":0,"alpha":"x","numeric":"1"}',
            '{"demod_name":"flex_numeric","capcode":123,"sync_baud":"bad","message":"abc"}',
            'FLEX_NEXT|1600/2|01.023.A|0001234567|SS|5|ALN|broken',
            'FLEX_NEXT|1600/2|01.023.A|0001234567|SG|5|ALN|3.0.K|GROUP_COUNT=2|missing',
        ):
            with self.subTest(line=line):
                self.assertIsNone(parse_line(line))


if __name__ == '__main__':
    unittest.main()
