"""DNS server for validating the preview URL certificate: answers only for the challenge name."""
import os
import struct
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "preview"))
import acme_dns as d  # noqa: E402


def query(name, qtype=d.TXT, flags=0x0100):
    return struct.pack("!HHHHHH", 0x1234, flags, 1, 0, 0, 0) + d.encode_name(name) + struct.pack("!HH", qtype, 1)


def header(resp):
    return struct.unpack("!HHHHHH", resp[:12])


def test_txt_values_are_served_authoritatively():
    r = d.answer(query("_ACME-challenge.vm.usehangar.ai"), ["tok-one", "tok-two"])
    qid, flags, qd, an, ns, ar = header(r)
    assert qid == 0x1234 and flags & 0x8000 and flags & 0x0400 and flags & 0xF == 0
    assert (qd, an, ns) == (1, 2, 0) and b"\x07tok-one" in r and b"\x07tok-two" in r


def test_other_names_are_refused():
    r = d.answer(query("usehangar.ai"), ["tok"])
    _, flags, _, an, _, _ = header(r)
    assert flags & 0xF == d.REFUSED and an == 0 and b"tok" not in r and not flags & 0x0400


def test_other_types_get_nodata_with_soa():
    _, flags, _, an, ns, _ = header(d.answer(query(d.ZONE, qtype=1), ["tok"]))
    assert flags & 0xF == 0 and an == 0 and ns == 1


def test_ns_and_soa():
    assert header(d.answer(query(d.ZONE, qtype=d.NS_T), []))[3] == 1
    assert header(d.answer(query(d.ZONE, qtype=d.SOA), []))[3] == 1


def test_garbage_and_responses_are_ignored():
    assert d.answer(b"\x00" * 5, []) is None
    assert d.answer(query(d.ZONE, flags=0x8000), []) is None
    assert d.answer(query(d.ZONE)[:-3], []) is None


def test_non_query_opcode_is_notimp():
    assert header(d.answer(query(d.ZONE, flags=0x2800), []))[1] & 0xF == d.NOTIMP
