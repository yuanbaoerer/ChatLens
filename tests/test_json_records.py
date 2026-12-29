"""Bounded archive readers use byte offsets, not character positions."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from core import json_records


class JsonRecordTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.meta = {'name': '🍀中文 "messages":[', 'options': {'flag': True}}

    def document(self, fmt, rows):
        path = self.root / ('会话.' + fmt)
        parts = [json.dumps(row, ensure_ascii=False).encode('utf8') for row in rows]
        if fmt == 'json':
            header = b'{"metadata":' + json.dumps(self.meta, ensure_ascii=False).encode() + b',"messages":['
            body = b','.join(parts)
            tail = b'],"count":' + str(len(rows)).encode() + b'}'
        else:
            header = json.dumps({'metadata': self.meta}, ensure_ascii=False).encode() + b'\n'
            body = b''.join(part + b'\n' for part in parts)
            tail = b''
        path.write_bytes(header + body + tail)
        return path, (self.meta, len(header), len(body))

    def test_empty_and_non_ascii_records_across_block_boundaries(self):
        rows = [{'s': '},{ 😀 中文\n],"count":2}', 'nested': [{}, {'messages': []}]}, {}, {'s': '🪴' * 25000}]
        for fmt in ('json', 'jsonl'):
            for data in ([], rows):
                path, expected = self.document(fmt, data)
                self.assertEqual(json_records.layout(path, len(data)), expected)
                for block in (1, 3, 31, 53, 32768):
                    with patch.object(json_records, '_BLOCK', block):
                        self.assertEqual(list(json_records.iter_records(path, len(data), lambda: None)), data)

    def test_no_whole_file_limit_and_early_close(self):
        path, _ = self.document('json', [{}])
        with path.open('wb') as stream:
            stream.write(b'{"metadata":{},"messages":[{},')
            # A sparse invalid tail must never be read to extract the first record.
            stream.seek(65 * 1024**2)
            stream.write(b'{}],"count":2}')
        self.assertGreater(json_records.layout(path, 2)[2], 64 * 1024**2)
        with closing(json_records.iter_records(path, 2, lambda: None)) as rows:
            self.assertEqual(next(rows), {})
        path.unlink()

    def test_bad_structure_count_and_size_are_rejected(self):
        for fmt in ('json', 'jsonl'):
            path, _ = self.document(fmt, [{'k': 0}, {'v': 1}])
            raw = path.read_bytes()
            for malformed in (raw[:-1], raw.replace(b'metadata', b'noheader'),
                              raw.replace(b'{"v": 1}', b'null'), raw.replace(b'"v"', b'"\xff"'),
                              raw.replace(b'{"v": 1}', b'{"v": NaN}'), raw.replace(b'{"v": 1}', b'{}{}')):
                path.write_bytes(malformed)
                with self.assertRaisesRegex(ValueError, '^归档文件已改动或不完整'):
                    list(json_records.iter_records(path, 2, lambda: None))
            path.write_bytes(raw)
            for count in (0, 1, 3, -1, True):
                with self.assertRaises(ValueError):
                    list(json_records.iter_records(path, count, lambda: None))
            with patch.object(json_records, '_LIMIT', 7), self.assertRaises(ValueError):
                list(json_records.iter_records(path, 2, lambda: None))

    def test_cancellation_keeps_original_exception(self):
        def cancel():
            raise ValueError('user cancelled')

        for fmt in ('json', 'jsonl'):
            path, _ = self.document(fmt, [{}])
            with self.assertRaisesRegex(ValueError, 'user cancelled'):
                next(json_records.iter_records(path, 1, cancel))
