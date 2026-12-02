"""One-shot isolated DOCX reader. Only UTF-8 text leaves this process."""

import io
import os
import re
import sys
import zipfile
from pathlib import PurePosixPath

MIB = 1024**2
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def limits():
    if os.name == "posix":
        import resource

        for kind, budget in (
            (resource.RLIMIT_CPU, 90),
            (resource.RLIMIT_AS, 512 * MIB),
            (resource.RLIMIT_FSIZE, 0),
        ):
            resource.setrlimit(kind, (budget, budget))


def parse(data):
    from defusedxml.ElementTree import fromstring

    if len(data) > 25 * MIB:
        raise ValueError()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        entries = z.infolist()
        if len(entries) > 5000 or sum(f.file_size for f in entries) > 100 * MIB:
            raise ValueError()
        seen = set()
        for f in entries:
            name = f.filename.replace("\\", "/")
            p = PurePosixPath(name)
            folded = str(p).casefold()
            if (
                p.is_absolute()
                or ".." in p.parts
                or re.match(r"^[A-Za-z]:", name)
                or (f.external_attr >> 16) & 0xF000 == 0xA000
            ):
                raise ValueError()
            if folded in seen or f.flag_bits & 1 or folded.endswith((".exe", "vbaproject.bin")):
                raise ValueError()
            seen.add(folded)
            if folded.endswith(".rels"):
                if f.file_size > MIB or any(
                    n.attrib.get("TargetMode", "").lower() == "external"
                    for n in fromstring(z.read(f)).iter()
                ):
                    raise ValueError()
        root = fromstring(z.read("word/document.xml"))
        paragraphs = []
        for p in root.iter("{" + WORD + "}p"):
            segments = []
            for n in p.iter():
                if n.tag == "{" + WORD + "}t":
                    segments.append(n.text or "")
                elif n.tag == "{" + WORD + "}tab":
                    segments.append("\t")
                elif n.tag in ("{" + WORD + "}br", "{" + WORD + "}cr"):
                    segments.append("\n")
            paragraphs.append("".join(segments))
        result = "\n".join(paragraphs).encode("utf-8")
        if len(result) > 25 * MIB:
            raise ValueError()
        return result


if __name__ == "__main__":
    try:
        limits()
        sys.stdout.buffer.write(parse(sys.stdin.buffer.read(25 * MIB + 1)))
    except Exception:
        sys.exit(2)
