import json
import unittest

from decoding import parse_record


class RecordsTest(unittest.TestCase):
    def parse(self, **fields):
        return parse_record(json.dumps(fields).encode())

    def flex(self, **overrides):
        fields = {
            'demod_name': 'FLEX_NEXT',
            'msg_type': 'alphanumeric',
            'addr_type': 'S',
            'capcode': 123456,
            'baud': 1600,
            'level': 2,
            'fragment': 'complete',
            'message': 'TEST',
        }
        return self.parse(**(fields | overrides))

    def test_pocsag_preserves_decoder_text_and_quality(self):
        kind, page = self.parse(
            demod_name='POCSAG512',
            address=111111,
            function=3,
            complete=True,
            inverted=True,
            alpha='  FIELD<ETX>VALUE\n',
            timestamp='2026-01-01T00:00:00',
        )
        self.assertEqual(kind, 'page')
        self.assertEqual(
            (page.protocol, page.baud, page.recipient, page.content), ('POCSAG', 512, '111111', 'FIELD VALUE')
        )
        self.assertEqual(page.metadata['decoder_text'], '  FIELD<ETX>VALUE\n')
        self.assertEqual(page.metadata['timestamp'], '2026-01-01T00:00:00')
        self.assertTrue(page.metadata['inverted'])
        self.assertNotIn('alpha', page.metadata)

    def test_only_completed_address_only_pocsag_is_tone(self):
        fields = {'demod_name': 'POCSAG2400', 'address': 100, 'function': 3}
        self.assertEqual(self.parse(**fields, complete=True)[1].content_type, 'tone')
        self.assertEqual(self.parse(**fields, complete=False), ('incomplete', None))
        self.assertEqual(self.parse(**fields, complete=True, alpha=None), ('malformed', None))

    def test_flex_group_reassembles_to_single_page(self):
        kind, page = self.flex(
            addr_type='T',
            capcode=2029569,
            group_capcodes=[123456, 2040000],
            is_group=True,
            fragment='reassembled',
            total_fragments=3,
            retransmission='improved',
            flextime={'date': {'value': '2026-01-01', 'age_frames': 1}},
        )
        self.assertEqual(kind, 'page')
        self.assertEqual(page.recipient, '2029569')
        self.assertEqual(page.metadata['group_capcodes'], [123456, 2040000])
        self.assertEqual(page.metadata['total_fragments'], 3)
        self.assertEqual(page.metadata['retransmission'], 'improved')
        self.assertEqual(page.metadata['flextime']['date']['age_frames'], 1)
        self.assertNotIn('message', page.metadata)

    def test_flex_address_and_payload_types(self):
        cases = (
            ({'msg_type': 'numbered_numeric', 'message': '1234'}, 'numeric', '1234'),
            ({'msg_type': 'short_msg', 'type_tag': 'TON', 'message': ''}, 'tone', ''),
            ({'msg_type': 'short_msg', 'smsg_sub_type': 'numeric', 'message': '119'}, 'numeric', '119'),
            ({'msg_type': 'binary', 'message': '0034A0'}, 'binary', '0034A0'),
            ({'msg_type': 'secure', 'sec_subtype': 'binary', 'message': 'FF'}, 'binary', 'FF'),
        )
        for fields, content_type, content in cases:
            with self.subTest(**fields):
                kind, page = self.flex(addr_type='L', capcode=4297068542, **fields)
                self.assertEqual(kind, 'page')
                self.assertEqual(
                    (page.recipient, page.content_type, page.content), ('4297068542', content_type, content)
                )

    def test_damaged_readable_pages_are_retained(self):
        for flag in ('frag_seq_error', 'reassembly_truncated', 'uncorrectable_body_words', 'body_truncated'):
            with self.subTest(flag=flag):
                kind, page = self.flex(fragment='reassembled', message='READ?BLE', **{flag: 1})
                self.assertEqual(kind, 'page')
                self.assertEqual(page.content, 'READ?BLE')
                self.assertEqual(page.metadata[flag], 1)

    def test_empty_non_tone_and_control_markers(self):
        self.assertEqual(self.flex(message=' <ETX> '), ('incomplete', None))
        fields = {'demod_name': 'POCSAG1200', 'address': 100, 'function': 3, 'complete': True}
        self.assertEqual(self.parse(**fields, alpha='<NUL> <ETX>'), ('incomplete', None))
        kind, page = self.parse(**fields, alpha='A<US>B<RS>C<GS>D<FS>E')
        self.assertEqual(kind, 'page')
        self.assertEqual(page.content, 'A B C D E')

    def test_classifies_non_pages_and_invalid_output(self):
        cases = (
            ({'fragment': 'fragment_start'}, 'fragment'),
            ({'fragment': 'fragment_orphan', 'msg_type': 'binary'}, 'fragment'),
            ({'fragment': 'reassembled_partial'}, 'incomplete'),
            ({'addr_type': 'O'}, 'network'),
            ({'addr_type': 'I'}, 'network'),
            ({'msg_type': 'biw_date'}, 'network'),
            ({'msg_type': 'instruction'}, 'network'),
            ({'msg_type': 'bch_stats'}, 'diagnostic'),
            ({'msg_type': 'new_decoder_type'}, 'unsupported'),
            ({'msg_type': 'secure', 'sec_subtype': 'vendor'}, 'unsupported'),
            ({'fragment': 'new_fragment_type'}, 'unsupported'),
            ({'baud': '1600'}, 'malformed'),
            ({'capcode': True}, 'malformed'),
        )
        for fields, kind in cases:
            with self.subTest(**fields):
                self.assertEqual(self.flex(**fields), (kind, None))
        for line in (b'null', b'[]', b'\xff', b'{"message":', b'POCSAG1200: Address: 100'):
            with self.subTest(line=line):
                self.assertEqual(parse_record(line), ('malformed', None))
