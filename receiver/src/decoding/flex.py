"""FLEX JSON and FLEX/FLEX_NEXT text contracts from multimon-ng 1.4.1."""

import re

from decoding.page import ParsedPage
from util import clean

_JSON_TYPES = {
    'flex_alphanumeric': 'alpha',
    'flex_numeric': 'numeric',
    'flex_tone_only': 'tone',
    'flex_unknown': 'unknown',
}
_TEXT_TYPES = {'ALN': 'alpha', 'NUM': 'numeric', 'TON': 'tone', 'BIN': 'binary', 'UNK': 'unknown'}
_TIMESTAMP = r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}'
_FLEX_PIPE = re.compile(
    rf'^FLEX\|(?:(?P<timestamp>{_TIMESTAMP})\|)?'
    r'(?P<baud>\d+)/(?P<level>\d+)/(?:(?P<fragment>[KCF?])/)?(?P<phase>[A-D])'
    r'\|(?P<cycle>\d+)\.(?P<frame>\d+)\|(?P<addresses>\d+(?: \d+)*|\[\d+\])'
    r'\|(?P<kind>ALN|NUM|TON|UNK)(?:\|| )?(?P<payload>.*)$'
)
_FLEX_SPACE = re.compile(
    rf'^FLEX:\s+(?P<timestamp>{_TIMESTAMP})\s+'
    r'(?P<baud>\d+)/(?P<level>\d+)/(?:(?P<fragment>[KCF?])/)?(?P<phase>[A-D])'
    r'\s+(?P<cycle>\d+)\.(?P<frame>\d+)\s+\[(?P<addresses>\d+)\]'
    r'\s+(?P<kind>ALN|NUM|TON|UNK)(?: (?P<payload>.*))?$'
)
_NEXT = re.compile(
    r'^FLEX_NEXT\|(?P<baud>\d+)/(?P<level>\d+)\|(?P<cycle>\d+)\.(?P<frame>\d+)\.(?P<phase>[A-D])'
    r'\|(?P<address>\d+)\|(?P<address_type>[LS])(?P<group>[GS])\|(?P<page_type>\d+)'
    r'\|(?P<kind>ALN|NUM|TON|BIN|UNK)\|(?P<payload>.*)$'
)
_FRAGMENT = re.compile(r'^([0-3])\.([01])\.([KCF?])\|(.*)$')


def _capcode(value):
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if not str(value).isascii() or not str(value).isdigit():
        return None
    number = int(value)
    return str(number) if number <= 4297068542 else None


def parse_json(msg: dict) -> ParsedPage | None:
    demod = msg.get('demod_name')
    if not isinstance(demod, str) or demod not in _JSON_TYPES:
        return None
    recipient = _capcode(msg.get('capcode'))
    baud = msg.get('sync_baud')
    if recipient is None or type(baud) is not int or baud not in (1600, 3200):
        return None
    kind = _JSON_TYPES[demod]
    if kind == 'tone':
        if any(not isinstance(msg.get(key, ''), str) for key in ('tone', 'tone_long')):
            return None
        payload = msg.get('tone', '') + msg.get('tone_long', '')
    else:
        payload = msg.get('message')
        if not isinstance(payload, str):
            return None
    return ParsedPage('FLEX', baud, recipient, clean(payload), kind, dict(msg))


def _frame_metadata(fields):
    return {
        'sync_baud': int(fields['baud']),
        'sync_level': int(fields['level']),
        'cycle_number': int(fields['cycle']),
        'frame_number': int(fields['frame']),
        'phase_number': fields['phase'],
    }


def _parse_next(match):
    fields = match.groupdict()
    recipient = _capcode(fields['address'])
    if recipient is None:
        return None
    kind = _TEXT_TYPES[fields['kind']]
    payload = fields['payload']
    metadata = {
        **_frame_metadata(fields),
        'demod_name': 'FLEX_NEXT',
        'address_type': fields['address_type'],
        'group_message': fields['group'] == 'G',
        'page_type': int(fields['page_type']),
    }
    if kind == 'alpha':
        fragment = _FRAGMENT.fullmatch(payload)
        if not fragment:
            return None
        sequence, continuation, flag, payload = fragment.groups()
        metadata.update(fragment=int(sequence), continuation=bool(int(continuation)), fragment_flag=flag)
        if metadata['group_message']:
            # The patched decoder emits a count before the group recipient list.
            # Unpatched 1.4.1 has no delimiter between that list and the payload.
            count = re.match(r'^GROUP_COUNT=(\d+)\|', payload)
            if count:
                number = int(count[1])
                parts = payload[count.end() :].split('|', number)
                if len(parts) != number + 1:
                    return None
                members = [_capcode(part) for part in parts[:-1]]
                if any(member is None for member in members):
                    return None
                metadata['group_capcodes'] = members
                payload = parts[-1]
            else:
                members = []
                while (member := re.match(r'^(\d{10})\|', payload)) and _capcode(member[1]) is not None:
                    members.append(_capcode(member[1]))
                    payload = payload[member.end() :]
                metadata['group_capcodes'] = members
                metadata['group_boundary_ambiguous'] = True
        # Upstream doubles percent characters; the original emitted form remains in raw_line.
        payload = payload.replace('%%', '%')
    metadata['message'] = payload
    return ParsedPage('FLEX', int(fields['baud']), recipient, clean(payload), kind, metadata)


def parse_text(line: str) -> ParsedPage | None:
    if match := _NEXT.fullmatch(line):
        return _parse_next(match)
    match = _FLEX_PIPE.fullmatch(line) or _FLEX_SPACE.fullmatch(line)
    if not match:
        return None
    fields = match.groupdict()
    addresses = [_capcode(part) for part in fields['addresses'].strip('[]').split()]
    if any(address is None for address in addresses):
        return None
    metadata = {
        **_frame_metadata(fields),
        'demod_name': 'FLEX',
        'timestamp': fields['timestamp'],
        'fragment_flag': fields['fragment'],
        'group_capcodes': addresses[1:],
        'message': fields['payload'] or '',
    }
    kind = _TEXT_TYPES[fields['kind']]
    return ParsedPage('FLEX', int(fields['baud']), addresses[0], clean(metadata['message']), kind, metadata)
