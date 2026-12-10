"""CI only: which installed Windows fonts can draw every symbol of the model vocabulary?"""
import ctypes
import json
import sys
from ctypes import wintypes

vocab = json.load(open(sys.argv[1], encoding="utf-8"))
symbols = sorted({ch for tok in vocab if not tok.startswith("<") for ch in tok})

gdi32 = ctypes.WinDLL("gdi32")
user32 = ctypes.WinDLL("user32")
user32.GetDC.restype = wintypes.HDC
user32.GetDC.argtypes = [wintypes.HWND]
gdi32.CreateFontW.restype = wintypes.HFONT
gdi32.CreateFontW.argtypes = [ctypes.c_int] * 5 + [wintypes.DWORD] * 8 + [wintypes.LPCWSTR]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.GetTextFaceW.argtypes = [wintypes.HDC, ctypes.c_int, wintypes.LPWSTR]
gdi32.GetGlyphIndicesW.restype = wintypes.DWORD
gdi32.GetGlyphIndicesW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.WORD), wintypes.DWORD]

hdc = user32.GetDC(None)
report = {}
for face in ["Segoe UI", "Arial", "Calibri", "Cambria", "Times New Roman", "Lucida Sans Unicode",
             "Microsoft Sans Serif", "Tahoma", "Segoe UI Symbol", "Segoe UI Historic", "Malgun Gothic",
             "Consolas", "Courier New", "Gentium Plus", "Charis SIL", "Doulos SIL"]:
    hfont = gdi32.CreateFontW(-20, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 0, 0, face)
    old = gdi32.SelectObject(hdc, hfont)
    actual = ctypes.create_unicode_buffer(64)
    gdi32.GetTextFaceW(hdc, 64, actual)
    missing = []
    for ch in symbols:
        idx = (wintypes.WORD * 1)()
        gdi32.GetGlyphIndicesW(hdc, ch, 1, idx, 1)  # GGI_MARK_NONEXISTING_GLYPHS
        if idx[0] == 0xFFFF:
            missing.append(ch)
    gdi32.SelectObject(hdc, old)
    gdi32.DeleteObject(hfont)
    report[face] = {"face": actual.value, "missing": len(missing),
                    "chars": " ".join(f"{c}(U+{ord(c):04X})" for c in missing)}
print(json.dumps({"symbols": len(symbols), "fonts": report}, ensure_ascii=False))
