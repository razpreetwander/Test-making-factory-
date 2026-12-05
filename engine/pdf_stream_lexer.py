#!/usr/bin/env python3
r"""
Universal PDF Content-Stream Lexer & Exam-Wise Question Parser
Extracts digital text from multi-column exam PDFs (like Adda247 / Pinnacle / PYQ books)
preserving escaped parentheses \( \), TJ kerning, Match-the-Following tables, and Answer Keys.
"""

import re
import zlib
import json
import sys

def extract_text_from_pdf_stream(dec_bytes):
    s = dec_bytes.decode('latin1', errors='ignore')
    out = []
    i = 0
    n = len(s)

    def read_pdf_string(idx):
        idx += 1
        buf = []
        depth = 1
        while idx < n and depth > 0:
            ch = s[idx]
            if ch == '\\':
                idx += 1
                if idx < n:
                    esc = s[idx]
                    if esc == 'n': buf.append('\n')
                    elif esc == 'r': buf.append('\r')
                    elif esc == 't': buf.append('\t')
                    elif esc in ('(', ')', '\\'): buf.append(esc)
                    elif esc.isdigit():
                        oct_str = esc
                        for _ in range(2):
                            if idx + 1 < n and s[idx+1].isdigit():
                                idx += 1
                                oct_str += s[idx]
                            else:
                                break
                        try:
                            code = int(oct_str, 8)
                            if code in (0o221, 0o222): buf.append("'")
                            elif code in (0o223, 0o224): buf.append('"')
                            elif code == 0o226: buf.append('-')
                            elif code == 0o251: buf.append('©')
                            elif code == 0o260: buf.append('°')
                            elif code == 0o227: buf.append('—')
                            else: buf.append(chr(code))
                        except Exception:
                            pass
                    else:
                        buf.append(esc)
            elif ch == '(':
                depth += 1
                buf.append(ch)
            elif ch == ')':
                depth -= 1
                if depth > 0:
                    buf.append(ch)
            else:
                buf.append(ch)
            idx += 1
        return ''.join(buf), idx

    while i < n:
        ch = s[i]
        if ch == '(':
            txt, i = read_pdf_string(i)
            out.append(txt)
        elif ch == '[':
            i += 1
            arr_buf = []
            while i < n and s[i] != ']':
                if s[i] == '(':
                    t, i = read_pdf_string(i)
                    arr_buf.append(t)
                elif s[i] == '-' or s[i].isdigit():
                    num_start = i
                    if s[i] == '-': i += 1
                    while i < n and (s[i].isdigit() or s[i] == '.'):
                        i += 1
                    try:
                        if float(s[num_start:i]) < -120:
                            arr_buf.append(' ')
                    except Exception:
                        pass
                else:
                    i += 1
            out.append(''.join(arr_buf))
            i += 1
        elif s[i:i+2] in ('Td', 'TD', 'T*', 'Tm') and (i == 0 or s[i-1].isspace() or s[i-1].isdigit()):
            out.append('\n')
            i += 2
        else:
            i += 1

    lines = []
    for line in ''.join(out).splitlines():
        line = re.sub(r'[ \t]+', ' ', line).strip()
        if line:
            lines.append(line)
    return '\n'.join(lines)

def dump_pdf_text_streams(pdf_path, out_txt_path, start_marker=None, end_marker=None):
    with open(pdf_path, 'rb') as f:
        d = f.read()

    streams = []
    for m in re.finditer(rb'stream[\r\n]+([\s\S]*?)endstream', d):
        raw = m.group(1).strip()
        try:
            dec = zlib.decompress(raw)
            if b'TJ' in dec or b'Tj' in dec:
                txt = extract_text_from_pdf_stream(dec)
                if len(txt.strip()) > 20:
                    streams.append(txt)
        except Exception:
            pass

    s_idx = 0
    e_idx = len(streams)
    if start_marker:
        for idx, t in enumerate(streams):
            first = t.splitlines()[0] if t.splitlines() else ''
            if start_marker.lower() in first.lower():
                s_idx = idx + 1
                break
    if end_marker:
        for idx in range(s_idx, len(streams)):
            first = streams[idx].splitlines()[0] if streams[idx].splitlines() else ''
            if end_marker.lower() in first.lower():
                e_idx = idx
                break

    with open(out_txt_path, 'w', encoding='utf-8') as f:
        for i, st in enumerate(streams[s_idx:e_idx]):
            f.write(f"\n=== PAGE_STREAM {s_idx + i + 1} ===\n{st}\n")
    print(f"Extracted {e_idx - s_idx} pages to {out_txt_path}")

if __name__ == '__main__':
    if len(sys.argv) < 3:
        print("Usage: python3 pdf_stream_lexer.py <input.pdf> <output.txt> [start_marker] [end_marker]")
        sys.exit(1)
    s_m = sys.argv[3] if len(sys.argv) > 3 else None
    e_m = sys.argv[4] if len(sys.argv) > 4 else None
    dump_pdf_text_streams(sys.argv[1], sys.argv[2], s_m, e_m)
