"""POCSAG output from multimon-ng 1.4.1 (JSON and text)."""

import re

from decoding.page import ParsedPage
from util import clean

_DEMOD = re.compile(r'POCSAG(512|1200|2400)')
_TEXT = re.compile(
    r'^(POCSAG(?:512|1200|2400)):\s+Address:\s+(\d+|-)\s+Function:\s+([0-3]|-)'
    r'(?:[ \t]+(Alpha|Numeric|Skyper):[ \t]?(.*))?[ \t]*$'
)


def _recipient(value):
    if value is None or value == '-':
        return ''
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    if not str(value).isascii() or not str(value).isdigit():
        return None
    number = int(value)
    return str(number) if number <= 2097151 else None


def parse_json(msg: dict) -> ParsedPage | None:
    demod = msg.get('demod_name')
    if not isinstance(demod, str) or not (match := _DEMOD.fullmatch(demod)):
        return None
    if 'address' not in msg or 'function' not in msg:
        return None
    recipient = _recipient(msg['address'])
    function = msg['function']
    if recipient is None or (function is not None and (type(function) is not int or not 0 <= function <= 3)):
        return None

    fields = [key for key in ('alpha', 'numeric', 'skyper') if key in msg]
    if len(fields) > 1 or (fields and not isinstance(msg[fields[0]], str)):
        return None
    kind = fields[0] if fields else 'tone'
    payload = msg[kind] if fields else ''
    metadata = dict(msg)
    if not recipient:
        metadata['partial'] = True
    return ParsedPage('POCSAG', int(match[1]), recipient, clean(payload), kind, metadata)


def parse_text(line: str) -> ParsedPage | None:
    match = _TEXT.fullmatch(line)
    if not match:
        return None
    demod, address, function, kind, payload = match.groups()
    msg = {
        'demod_name': demod,
        'address': None if address == '-' else int(address),
        'function': None if function == '-' else int(function),
    }
    if kind:
        msg[kind.lower()] = payload
    return parse_json(msg)
