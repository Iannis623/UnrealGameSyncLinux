import struct
import unittest

from unrealgamesynclinux.automation import decode_request, parse_uri


def wire_string(text):
    data = text.encode("utf-8"); length = len(data); prefix = bytearray()
    while length >= 128: prefix.append((length & 127) | 128); length >>= 7
    return bytes(prefix + bytes([length])) + data


class AutomationTests(unittest.TestCase):
    def test_uri_case_percent_encoding_and_sync_semantics(self):
        value = parse_uri("ugs://OpenProject?stream=%2F%2FDepot%2FMain&project=%2FGame%2FGame.uproject&sync=TRUE")
        self.assertEqual(value["action"], "syncproject")
        self.assertEqual(value["stream"], "//Depot/Main")
        self.assertEqual(value["project"], "/Game/Game.uproject")
        self.assertEqual(parse_uri("ugs://OpenIssue?id=123")["id"], 123)

    def test_uri_rejects_invalid_types_and_missing_arguments(self):
        for uri in ("https://OpenIssue?id=1", "ugs://OpenIssue", "ugs://OpenIssue?id=abc", "ugs://OpenProject?stream=s&project=p&sync=1", "ugs://Unknown?x=1"):
            with self.subTest(uri=uri), self.assertRaises(ValueError): parse_uri(uri)

    def test_original_dotnet_binary_request_layout(self):
        command = "echo 'hello world'"
        payload = wire_string("//Depot/Main") + struct.pack("<i", 123) + wire_string(command) + wire_string("/Game/ÜGame.uproject")
        self.assertEqual(decode_request(3, payload), {"action": "execute", "stream": "//Depot/Main", "changelist": 123, "command": command, "project": "/Game/ÜGame.uproject"})
        long_name = "x" * 200
        self.assertEqual(decode_request(5, wire_string(long_name) + wire_string("tool --arg"))["toolname"], long_name)

    def test_binary_decoder_rejects_truncated_and_oversized_fields(self):
        for kind, payload in ((4, b"\x01"), (0, b"\x10abc"), (3, b""), (99, b""), (5, b"\xff\xff\xff\xff\xff\x7f")):
            with self.subTest(kind=kind, payload=payload), self.assertRaises(ValueError): decode_request(kind, payload)


if __name__ == "__main__": unittest.main()
