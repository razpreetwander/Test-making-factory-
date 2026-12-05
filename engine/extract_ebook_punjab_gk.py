#!/usr/bin/env python3
r"""
Step 1: Proper PDF Content-Stream Lexer for 11000+ PYQs Punjab eBook.pdf
Extracts Section 2: Punjab General Knowledge (Pages 38-64, Streams 38-63).
Handles escaped parentheses \( \), TJ kerning arrays, and Td/Tm coordinates.
"""

import re
import zlib
import json
import os

import sys
KIT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT_ROOT, "engine"))
from paths import get_tmp_dir

PDF_PATH = sys.argv[1] if len(sys.argv) > 1 else os.path.join(KIT_ROOT, "inbox_pdfs", "11000_PYQs_Punjab_eBook.pdf")
OUT_RAW_TXT = sys.argv[2] if len(sys.argv) > 2 else os.path.join(get_tmp_dir(), "ebook_punjab_gk_raw.txt")
OUT_JSON = sys.argv[3] if len(sys.argv) > 3 else os.path.join(get_tmp_dir(), "ebook_punjab_gk_parsed.json")

def extract_text_from_pdf_stream(dec_bytes):
    r"""
    Properly lexes PDF text operators (Tj, TJ, ', ") and positioning (Td, TD, T*, Tm, BT, ET)
    so escaped parentheses \( \) and word spacing are preserved accurately.
    """
    s = dec_bytes.decode('latin1', errors='ignore')
    out = []
    i = 0
    n = len(s)
    
    def read_pdf_string(idx):
        # s[idx] == '('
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
                        # octal \ddd
                        oct_str = esc
                        for _ in range(2):
                            if idx + 1 < n and s[idx+1].isdigit():
                                idx += 1
                                oct_str += s[idx]
                            else:
                                break
                        try:
                            code = int(oct_str, 8)
                            # Common Windows-1252 / PDFDocEncoding fixes
                            if code == 0o221 or code == 0o222: buf.append("'")
                            elif code == 0o223 or code == 0o224: buf.append('"')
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

    # Tokenize BT..ET blocks
    while i < n:
        ch = s[i]
        if ch == '(':
            txt, i = read_pdf_string(i)
            out.append(txt)
        elif ch == '[':
            # TJ array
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
                        val = float(s[num_start:i])
                        if val < -120:
                            arr_buf.append(' ')
                    except Exception:
                        pass
                else:
                    i += 1
            out.append(''.join(arr_buf))
            i += 1
        elif s[i:i+2] in ('Td', 'TD', 'T*') and (i == 0 or s[i-1].isspace() or s[i-1].isdigit()):
            out.append('\n')
            i += 2
        elif s[i:i+2] == 'Tm' and (i == 0 or s[i-1].isspace() or s[i-1].isdigit()):
            out.append('\n')
            i += 2
        else:
            i += 1

    text = ''.join(out)
    # Clean up excessive spaces on each line
    lines = []
    for line in text.splitlines():
        line = re.sub(r'[ \t]+', ' ', line).strip()
        if line:
            lines.append(line)
    return '\n'.join(lines)

def main():
    with open(PDF_PATH, 'rb') as f:
        d = f.read()

    text_streams = []
    for m in re.finditer(rb'stream[\r\n]+([\s\S]*?)endstream', d):
        raw = m.group(1).strip()
        try:
            dec = zlib.decompress(raw)
            if b'TJ' in dec or b'Tj' in dec:
                txt = extract_text_from_pdf_stream(dec)
                if len(txt.strip()) > 30:
                    text_streams.append(txt)
        except Exception:
            pass

    print(f"Total decompressed text streams: {len(text_streams)}")

    # Find Punjab General Knowledge start and end
    start_idx = None
    end_idx = None
    for idx, t in enumerate(text_streams):
        first_line = t.splitlines()[0] if t.splitlines() else ''
        if start_idx is None and 'Punjab General Knowledge' in first_line and idx > 10:
            start_idx = idx
        elif start_idx is not None and 'General Studies' in first_line and idx > start_idx + 5:
            end_idx = idx
            break

    print(f"Punjab GK streams range: {start_idx} to {end_idx}")
    gk_streams = text_streams[start_idx + 1 : end_idx]

    with open(OUT_RAW_TXT, 'w', encoding='utf-8') as f:
        for i, st in enumerate(gk_streams):
            f.write(f"\n=== PAGE_STREAM {start_idx + 1 + i} ===\n")
            f.write(st + "\n")

    print(f"Saved clean extracted text of {len(gk_streams)} pages to {OUT_RAW_TXT}")

if __name__ == '__main__':
    main()
