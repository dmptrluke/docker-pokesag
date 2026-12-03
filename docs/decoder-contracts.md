# Receiver decoder contracts

The receiver builds multimon-ng 1.4.1, with the small output-only patch in
`receiver/multimon-ng-output.patch`. The contract tests use synthetic
records derived from the pinned source, not actual received messages.

## Output inventory

- [POCSAG](https://github.com/EliasOenal/multimon-ng/blob/1.4.1/pocsag.c#L543-L705):
  POCSAG512/1200/2400; address, function, alpha/numeric/skyper or tone
  (no payload field). A null address denotes a partial decode. The default
  upstream mode selects numeric or alpha by function; Skyper is only emitted
  if upstream is explicitly put in that mode. The receiver no longer passes
  `-e` (suppress tone/empty) or `-u` (heuristic pruning).
  `POCSAG_PARTIAL=true` additionally enables upstream `-p`; defaults to false.
- [FLEX](https://github.com/EliasOenal/multimon-ng/blob/1.4.1/demod_flex.c#L552-L937):
  JSON contains UTC decoder timestamp, capcode, sync baud/level, phase,
  cycle, frame, and a message or tone/tone_long. The patch adds alpha
  fragment/continuation/flag and group members, avoids using an uninitialised
  text offset in JSON group mode, and exports complete unknown codewords
  as an array and a hex message rather than copying one byte per word.
- [FLEX_NEXT](https://github.com/EliasOenal/multimon-ng/blob/1.4.1/demod_flex_next.c#L915-L937):
  emits text even with `--json`. Fields include baud, levels, cycle, frame,
  phase, capcode, long/short address, group status, numeric page type,
  ALN/NUM/TON/BIN/UNK, and ALN fragmentation information. The patch adds
  a group member count, making a numeric pipe-delimited payload distinguishable
  from group recipient prefixes. Unpatched records remain readable, but
  their group boundary is explicitly marked ambiguous.

Each decoded record keeps the exact emitted line (without its line terminator)
in `metadata.raw_line`, plus decoder fields. Invalid UTF-8 bytes are represented
as backslash escapes. The display/search content is normalized; the source
payload remains available in metadata. Both FLEX implementations use the
same FLEX protocol value and canonical decimal recipient; the decoder name
distinguishes their origin. Group messages and fragments are stored as emitted,
not reassembled or expanded to one row per recipient. Enabling both FLEX
decoders can create duplicate observations. No deduplication is performed.

Unrecognized/malformed stdout lines are counted per channel. They are not
inserted as pages. `MMNG_DUMP_DIR` can capture all nonblank stdout lines for
replay and diagnosis; such files may contain sensitive data.
`DISCARD_SPAM=true` still intentionally filters messages; disable it for
capture completeness. Data dropped within multimon-ng before emission,
including filtered partial receptions (unless enabled), cannot be recovered
by the Python parser. FLEX_NEXT already discards some control characters and
escapes others ambiguously; its raw output is the available source, not RF bits.

## Verification

Run parser tests without GNU Radio, a database or an SDR:

```sh
PYTHONPATH=receiver/src python3 -m unittest discover -s receiver/tests -v
```

The fixtures cover decoder families, tone/empty messages, payload delimiters,
partial addresses, fragments, group messages, binary/unknown payloads,
malformed records and raw output retention. They verify the parsing contract,
not RF reception or the C decoder implementation. CI also builds the exact upstream commit with the patch and runs:
- Generated POCSAG audio at 512, 1200 and 2400 baud, with known tone,
  numeric and alpha pages. The test compares actual executable stdout after
  parsing to the expected pages.
- Synthetic FLEX and FLEX_NEXT words through the actual patched output
  functions, verifying group membership, fragmentation, unknown words and
  payload delimiters. These are formatter tests, not FLEX RF/demodulation tests.

The Docker build applies the same patch to the pinned upstream source.
A fuller FLEX audio corpus and persistence-level verification remain needed.
The executable/formatter tests skip locally if their corresponding
`MMNG_BINARY`, `MMNG_FLEX_FIXTURE` and `MMNG_FLEX_NEXT_FIXTURE` paths are not set;
CI sets all three.
