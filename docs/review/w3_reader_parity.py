"""Do the two readers refuse the same illegal bytes with the same words?

Round-5 / S3-R1, task 4. The shipped parity test (`FallbackParityTest` in
`tests/test_cli_end_to_end.py`) is skipped by `--quick`, so the leader's run of this
tree did not measure refusal wording. This probe measures it directly: it takes one
real asset, derives a family of illegal containers by byte surgery, feeds *identical*
bytes to the core reader and to the CLI fallback reader, and compares the exception
type and the message character by character.

Nothing here writes to the repository: mutants go to a temporary directory that the
operating system removes.

usage: py -X utf8 docs/review/w3_reader_parity.py [source_asset] [--verbose]
"""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import traceback

HEADER_BYTES = 168
COUNTS_OFFSET = 120
PAYLOAD_SIZE_OFFSET = 16
MAGIC = b"ATRE"


def load_both():
    """Return (core_load, fallback_load), importing lazily."""
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.dirname(os.path.dirname(here)))
    from atreeviewer.core.resource import AtreeResource
    from atreeviewer.cli._fallback import FallbackResource
    return AtreeResource.load, FallbackResource.load


def mutate(name, blob):
    """Return (name, bytes) for one illegal container derived from a valid one."""
    b = bytearray(blob)

    def set8(off, val):
        b[off] = val

    def set32(off, val):
        b[off:off + 4] = struct.pack("<I", val)

    def set64(off, val):
        b[off:off + 8] = struct.pack("<Q", val)

    out = []
    if name == "empty":
        out.append((name, b""))
    elif name == "short_header":
        out.append((name, bytes(b[:64])))
    elif name == "bad_magic":
        b[0:4] = b"ATRX"
        out.append((name, bytes(b)))
    elif name == "container_version":
        set32(8, 3)
        out.append((name, bytes(b)))
    elif name == "format_version":
        set32(12, 3)
        out.append((name, bytes(b)))
    elif name == "lz4_flag_without_frame":
        b[168:172] = b"\x00\x00\x00\x00"
        out.append((name, bytes(b)))
    elif name == "payload_size_zero":
        set64(PAYLOAD_SIZE_OFFSET, 0)
        out.append((name, bytes(b)))
    elif name == "payload_size_bigger_than_file":
        set64(PAYLOAD_SIZE_OFFSET, len(blob) + 10 ** 7)
        out.append((name, bytes(b)))
    elif name == "payload_size_smaller_than_payload":
        set64(PAYLOAD_SIZE_OFFSET, 4)
        out.append((name, bytes(b)))
    elif name == "all_counts_zero":
        for i in range(12):
            set32(COUNTS_OFFSET + 4 * i, 0)
        out.append((name, bytes(b)))
    elif name == "counts_huge":
        set32(COUNTS_OFFSET + 4, 2 ** 31 - 1)
        out.append((name, bytes(b)))
    elif name == "nodes_zero_instances_nonzero":
        set32(COUNTS_OFFSET + 8, 0)
        out.append((name, bytes(b)))
    elif name == "truncated_payload":
        out.append((name, bytes(b[:len(b) // 2])))
    elif name == "payload_garbage":
        b[168:172] = b"\x04\x22\x4d\x18"
        for i in range(172, min(len(b), 172 + 4096)):
            b[i] = (i * 7) & 0xFF
        out.append((name, bytes(b)))
    elif name == "num_materials_huge":
        set32(116, 10 ** 6)
        out.append((name, bytes(b)))
    elif name == "name_blob_unterminated":
        # Wipe every NUL inside the material-name blob so the C-string walk runs over.
        names_len = struct.unpack_from("<I", b, COUNTS_OFFSET)[0]
        for i in range(168, 168 + names_len):
            if b[i] == 0:
                b[i] = ord("x")
        out.append((name, bytes(b)))
    return out


CASES = (
    "empty", "short_header", "bad_magic", "container_version", "format_version",
    "lz4_flag_without_frame", "payload_size_zero", "payload_size_bigger_than_file",
    "payload_size_smaller_than_payload", "all_counts_zero", "counts_huge",
    "nodes_zero_instances_nonzero", "truncated_payload", "payload_garbage",
    "num_materials_huge", "name_blob_unterminated",
)


def refuse(fn, path):
    """Return ('', repr(result)) on success, or (type_name, message) when it raises."""
    try:
        result = fn(path)
    except BaseException as exc:  # noqa: BLE001 - the refusal IS the measurement
        msg = str(exc)
        return type(exc).__name__, msg
    return "", "loaded %s" % type(result).__name__


def main(argv):
    asset = argv[0] if argv else r"assets\yoshino_cherry_01\Tree_Yoshino_Cherry_01_D.atree"
    verbose = "--verbose" in argv
    blob = open(asset, "rb").read()
    if blob[:4] != MAGIC:
        print("source is not an ATRE container: %s" % asset)
        return 2
    core_load, fallback_load = load_both()

    same_type = same_message = both_loaded = 0
    mismatches = []
    tmp = tempfile.mkdtemp(prefix="atree_parity_")
    for case in CASES:
        for name, data in mutate(case, blob):
            path = os.path.join(tmp, name + ".atree")
            with open(path, "wb") as handle:
                handle.write(data)
            try:
                ca, ma = refuse(core_load, path)
            except Exception:
                ca, ma = "PROBE_ERROR", traceback.format_exc(limit=1).replace("\n", " ")
            try:
                cb, mb = refuse(fallback_load, path)
            except Exception:
                cb, mb = "PROBE_ERROR", traceback.format_exc(limit=1).replace("\n", " ")
            os.remove(path)
            if not ca and not cb:
                both_loaded += 1
            if ca == cb:
                same_type += 1
            if ma == mb:
                same_message += 1
            if ca != cb or ma != mb:
                mismatches.append((name, ca, cb, ma, mb))
            print("%-32s core=%-22s fallback=%-22s message_equal=%s"
                  % (name, ca or "LOADED", cb or "LOADED", ma == mb))
            if verbose and (ca != cb or ma != mb):
                print("      core:     %s" % ma[:400])
                print("      fallback: %s" % mb[:400])
    print("")
    print("cases=%d  type agreement=%d  message agreement=%d  both loaded=%d"
          % (len(CASES), same_type, same_message, both_loaded))
    print("verbatim-identical refusals: %d of %d" % (same_message, len(CASES)))
    for name, ca, cb, ma, mb in mismatches:
        print("")
        print("MISMATCH %s" % name)
        print("  core     (%s): %s" % (ca, ma[:300]))
        print("  fallback (%s): %s" % (cb, mb[:300]))
        print("  lengths: core=%d fallback=%d" % (len(ma), len(mb)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
