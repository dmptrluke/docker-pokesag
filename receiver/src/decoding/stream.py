"""Translate one emitted decoder record without hiding malformed page output."""

import json

from decoding import flex, pocsag
from decoding.page import ParsedPage


def parse_line(line: str) -> ParsedPage | None:
    try:
        msg = json.loads(line)
    except json.JSONDecodeError:
        page = flex.parse_text(line) or pocsag.parse_text(line)
    else:
        if not isinstance(msg, dict):
            return None
        page = pocsag.parse_json(msg) or flex.parse_json(msg)
    if page is not None:
        page.metadata['raw_line'] = line
    return page
