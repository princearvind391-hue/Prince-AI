"""Tiny pure-Python PDF writer (no dependencies, tiny RAM use).
Uses built-in Helvetica, so only Latin characters print; others become '?'.
The Markdown notes file keeps full Unicode (e.g. Hindi)."""
import textwrap

W, H, M = 595, 842, 50
STYLES = {  # font, size, wrap chars
    "h1": ("F2", 16, 48), "h2": ("F2", 12, 66), "p": ("F1", 10, 90), "b": ("F1", 10, 86),
}


def _esc(s):
    s = s.encode("cp1252", "replace").decode("cp1252")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _blocks(r):
    B = [("h1", "PRINCE AI - Research Report"), ("p", "Task: " + r["task"]),
         ("p", "Date: " + r["finished"]), ("p", "Method: " + r["mode"]), ("sp", 6),
         ("h2", "Answer")]
    for p in r["summary"] or ["(no answer)"]:
        B.append(("b", p[1:].strip()) if p.startswith("\u2022") else ("p", p))
    if r["conflicts"]:
        B += [("sp", 6), ("h2", "Possible conflicting information (automatic check)")]
        B += [("b", c) for c in r["conflicts"]]
    if r["notes"]:
        B += [("sp", 6), ("h2", "Notes / uncertainty")] + [("b", n) for n in r["notes"]]
    B += [("sp", 6), ("h2", "Sources")]
    for s in r["sources"] or []:
        B += [("p", "%d. %s" % (s["n"], s["title"])), ("p", "    " + s["url"])]
    if r["skipped"]:
        B += [("sp", 6), ("h2", "Pages skipped")]
        B += [("b", "%s : %s" % (s["url"], s["reason"])) for s in r["skipped"]]
    allt = " ".join(t for k, t in B if k != "sp")
    if any(ord(c) > 255 for c in allt):
        B += [("sp", 6), ("p", "(Some characters are not supported in this PDF; "
                               "see the .md notes file for the full text.)")]
    return B


def make_pdf(r):
    pages, cur, y = [], [], H - M
    for kind, text in _blocks(r):
        if kind == "sp":
            y -= text
            continue
        font, size, width = STYLES[kind]
        lines = textwrap.wrap(text, width, break_long_words=True) or [""]
        for i, line in enumerate(lines):
            if y < M + size:
                pages.append(cur)
                cur, y = [], H - M
            x = M + (12 if kind == "b" else 0)
            prefix = "- " if kind == "b" and i == 0 else ("  " if kind == "b" else "")
            cur.append("BT /%s %d Tf %d %d Td (%s) Tj ET" % (font, size, x, y, _esc(prefix + line)))
            y -= size * 1.4
        y -= 3
    pages.append(cur)

    objs = []

    def add(b):
        objs.append(b)
        return len(objs)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
    kids = []
    for pg in pages:
        data = "\n".join(pg).encode("cp1252", "replace")
        cid = add(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        pid = add(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 %d %d] /Resources << /Font "
                   "<< /F1 3 0 R /F2 4 0 R >> >> /Contents %d 0 R >>" % (W, H, cid)).encode())
        kids.append(pid)
    objs[1] = ("<< /Type /Pages /Kids [%s] /Count %d >>"
               % (" ".join("%d 0 R" % k for k in kids), len(kids))).encode()

    out = bytearray(b"%PDF-1.4\n")
    offs = []
    for i, body in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)
