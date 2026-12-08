# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Henrik Rosenskjold (GISkon)
"""Compile the .ts translations to .qm without Qt's lrelease (pure Python).

    python build_qm.py                      every *.ts next to this file
    python build_qm.py some_file.ts …

Writes what QTranslator reads: the language, a hash table of the source texts
and per message its translation (UTF-16), source text and context. Unfinished,
obsolete and empty translations are left out, as lrelease does.
"""

import os
import struct
import sys
import xml.etree.ElementTree as ET

MAGIC = bytes.fromhex("3cb86418caef9c95cd211cbf60a1bddd")
LANGUAGE, HASHES, MESSAGES, NUMERUS_RULES = 0xA7, 0x42, 0x69, 0x88
END, TRANSLATION, SOURCE, CONTEXT = 1, 3, 6, 7


def elf_hash(data):
    """QTranslator's hash of source text + comment."""
    h = 0
    for c in data:
        h = ((h << 4) + c) & 0xFFFFFFFF
        g = h & 0xF0000000
        if g:
            h ^= g >> 24
        h &= ~g & 0xFFFFFFFF
    return h or 1


def read_ts(path):
    """(language, [(context, source, translation)]) of the finished translations."""
    root = ET.parse(path).getroot()
    out = []
    for ctx in root.iter("context"):
        name = ctx.findtext("name") or ""
        for msg in ctx.iter("message"):
            tr = msg.find("translation")
            if tr is None or tr.get("type") in ("unfinished", "obsolete", "vanished") or not (tr.text or ""):
                continue
            out.append((name, msg.findtext("source") or "", tr.text))
    return root.get("language") or "", out


def build(messages, language):
    body, table = bytearray(), []
    for context, source, translation in messages:
        src = source.encode("utf-8")
        table.append((elf_hash(src), len(body)))
        tr = translation.encode("utf-16-be")
        ctx = context.encode("utf-8")
        body += struct.pack(">BI", TRANSLATION, len(tr)) + tr
        body += struct.pack(">BI", SOURCE, len(src)) + src
        body += struct.pack(">BI", CONTEXT, len(ctx)) + ctx
        body += bytes([END])
    hashes = b"".join(struct.pack(">II", h, o) for h, o in sorted(table))
    lang = language.encode("utf-8")

    def section(tag, data):
        return struct.pack(">BI", tag, len(data)) + data
    return (MAGIC + section(LANGUAGE, lang) + section(HASHES, hashes) + section(MESSAGES, bytes(body))
            + section(NUMERUS_RULES, b"\x01\x01"))


def main(paths):
    here = os.path.dirname(os.path.abspath(__file__))
    paths = paths or [os.path.join(here, f) for f in sorted(os.listdir(here)) if f.endswith(".ts")]
    for ts in paths:
        language, messages = read_ts(ts)
        qm = os.path.splitext(ts)[0] + ".qm"
        with open(qm, "wb") as f:
            f.write(build(messages, language))
        print("%s: %d translations" % (os.path.basename(qm), len(messages)))


if __name__ == "__main__":
    main(sys.argv[1:])
