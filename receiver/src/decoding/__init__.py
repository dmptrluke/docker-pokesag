"""Map multimon-ng JSON lines to pages or explicitly classified observations."""

import json

from decoding.page import ParsedPage
from util import clean

_POCSAG_RATES = {'POCSAG512': 512, 'POCSAG1200': 1200, 'POCSAG2400': 2400}
_FLEX_TYPES = {
    'alphanumeric': 'alpha',
    'numeric': 'numeric',
    'special_numeric': 'numeric',
    'numbered_numeric': 'numeric',
    'binary': 'binary',
    'tone_only': 'tone',
}
_FLEX_NETWORK_TYPES = {
    'biw_sysid',
    'biw_countrycode',
    'biw_date',
    'biw_time',
    'biw_sysinfo',
    'instruction',
}
_FLEX_FRAGMENTS = {'fragment_start', 'fragment_mid', 'fragment_end', 'fragment_orphan', 'reassembled_partial'}


def parse_record(line: bytes) -> tuple[str, ParsedPage | None]:
    """Return a page only for a recognized, addressed and assembled message.

    Integrity flags are evidence from the decoder and are kept even when the
    decoded payload is usable. Incomplete and non-page records are counted by
    the caller and can be captured in full using the decoder dump.
    """
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return 'malformed', None
    if not isinstance(record, dict):
        return 'malformed', None

    demod = record.get('demod_name')
    if not isinstance(demod, str):
        return 'unsupported', None
    if 'error' in record:
        return 'diagnostic', None
    if demod in _POCSAG_RATES:
        return _pocsag_page(record, _POCSAG_RATES[demod])
    if demod == 'FLEX_NEXT':
        return _flex_page(record)
    return 'unsupported', None


def _pocsag_page(record, baud):
    address = record.get('address')
    if record.get('complete') is False:
        return 'incomplete', None
    if record.get('complete') is not True or type(address) is not int or not 0 <= address <= 0x1FFFFF:
        return 'malformed', None

    for key, content_type in (('alpha', 'alpha'), ('numeric', 'numeric'), ('skyper', 'alpha')):
        if key in record:
            return _page(record, 'POCSAG', baud, address, content_type, key, {'address'})
    return _page(record, 'POCSAG', baud, address, 'tone', None, {'address'})


def _flex_page(record):
    kind = record.get('msg_type')
    if not isinstance(kind, str):
        return 'malformed', None
    if kind in ('bch_stats', 'frame_transmissions'):
        return 'diagnostic', None
    if kind in _FLEX_NETWORK_TYPES or record.get('addr_type') in ('N', 'O', 'I'):
        return 'network', None

    content_type = _FLEX_TYPES.get(kind)
    if kind == 'secure':
        subtype = record.get('sec_subtype')
        content_type = subtype if subtype in ('alpha', 'binary') else None
    elif kind == 'short_msg':
        if record.get('type_tag') == 'TON':
            content_type = 'tone'
        elif record.get('smsg_sub_type') == 'numeric':
            content_type = 'numeric'

    fragment = record.get('fragment')
    if isinstance(fragment, str) and fragment in _FLEX_FRAGMENTS:
        return 'incomplete' if fragment == 'reassembled_partial' else 'fragment', None
    if content_type is None or fragment not in ('complete', 'reassembled'):
        return 'unsupported', None
    incomplete = ('frag_seq_error', 'reassembly_truncated', 'body_truncated', 'uncorrectable_body_words')
    if any(record.get(field) for field in incomplete):
        return 'incomplete', None

    baud, address = record.get('baud'), record.get('capcode')
    if type(baud) is not int or baud not in (1600, 3200) or type(address) is not int or address < 1:
        return 'malformed', None
    if record.get('addr_type') not in ('S', 'L', 'T'):
        return 'unsupported', None
    return _page(record, 'FLEX', baud, address, content_type, 'message', {'baud', 'capcode'})


def _page(record, protocol, baud, address, content_type, payload_key, projected):
    payload = record.get(payload_key, '' if content_type == 'tone' else None)
    if not isinstance(payload, str):
        return 'malformed', None
    content = payload if content_type == 'binary' else clean(payload)
    metadata = {key: value for key, value in record.items() if key not in projected and key != payload_key}
    if content != payload:
        metadata['decoder_text'] = payload
    if payload_key == 'skyper':
        metadata['encoding'] = 'skyper'
    return 'page', ParsedPage(protocol, baud, str(address), content, content_type, metadata)
