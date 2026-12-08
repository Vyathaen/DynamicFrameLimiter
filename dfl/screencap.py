"""Turn a Tk widget into a PNG file or a clipboard image, with no dependencies.

Tk can save a canvas as PostScript and nothing else; the graphs are wanted as a
picture to paste into a chat. So the widget's own window is read back with GDI -
which is what drew it - and the pixels are written as a PNG by hand (zlib from
the standard library is all a PNG needs) or handed to the clipboard as a DIB.

PrintWindow with PW_RENDERFULLCONTENT is tried first, so an obscured window still
captures correctly; plain BitBlt is the fallback. Every handle-taking call gets
an explicit restype: the ctypes default is a 32-bit int, which truncates the
64-bit handles these functions return on this platform.
"""
from __future__ import annotations

import ctypes
import struct
import tkinter as tk
import zlib
from ctypes import wintypes
from pathlib import Path

PW_RENDERFULLCONTENT = 0x00000002
CF_DIB = 8
GMEM_MOVEABLE = 0x0002
BI_RGB = 0
SRCCOPY = 0x00CC0020

_BOUND = False


class CaptureError(RuntimeError):
    """The widget could not be read as pixels."""


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def header(width: int, height: int) -> BITMAPINFOHEADER:
    """A row-ordered 32-bit header; a negative height means top-down."""
    return BITMAPINFOHEADER(
        biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=width, biHeight=-height,
        biPlanes=1, biBitCount=32, biCompression=BI_RGB,
        biSizeImage=width * height * 4)


def _bind() -> None:
    """Declare the signatures once, so no handle is truncated."""
    global _BOUND
    if _BOUND:
        return
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    kernel32 = ctypes.windll.kernel32

    user32.GetDC.restype = wintypes.HDC
    user32.GetDC.argtypes = [wintypes.HWND]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.PrintWindow.restype = wintypes.BOOL
    user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.SetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.CloseClipboard.restype = wintypes.BOOL

    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleBitmap.restype = wintypes.HANDLE
    gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int,
                                             ctypes.c_int]
    gdi32.DeleteObject.argtypes = [wintypes.HANDLE]
    gdi32.SelectObject.restype = wintypes.HANDLE
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HANDLE]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.HDC,
                             ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    gdi32.GetDIBits.restype = ctypes.c_int
    gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HANDLE, wintypes.UINT,
                                wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(BITMAPINFO), wintypes.UINT]

    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
    _BOUND = True


def capture(widget: tk.Misc) -> tuple[int, int, bytes]:
    """Pixels of one widget as (width, height, BGRA bytes)."""
    _bind()
    widget.update_idletasks()
    width = int(widget.winfo_width())
    height = int(widget.winfo_height())
    if width < 4 or height < 4:
        raise CaptureError("the window is too small to capture yet")

    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    hwnd = int(widget.winfo_id())
    screen = user32.GetDC(hwnd)
    if not screen:
        raise CaptureError("could not open the window's device context")
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    if not memory or not bitmap:
        user32.ReleaseDC(hwnd, screen)
        raise CaptureError("could not allocate a bitmap for the window")
    previous = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory, PW_RENDERFULLCONTENT):
            gdi32.BitBlt(memory, 0, 0, width, height, screen, 0, 0, SRCCOPY)
        info = BITMAPINFO()
        info.bmiHeader = header(width, height)
        buffer = ctypes.create_string_buffer(width * height * 4)
        copied = gdi32.GetDIBits(memory, bitmap, 0, height, buffer,
                                 ctypes.byref(info), 0)
        if not copied:
            raise CaptureError("could not read the window's pixels")
        return width, height, buffer.raw
    finally:
        if previous:
            gdi32.SelectObject(memory, previous)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(hwnd, screen)


def _rgb_rows(width: int, height: int, pixels: bytes) -> bytes:
    """PNG scanlines: a filter byte then RGB, from the BGRA buffer."""
    rows = bytearray()
    stride = width * 4
    for y in range(height):
        start = y * stride
        row = pixels[start:start + stride]
        rgb = bytearray(width * 3)
        rgb[0::3] = row[2::4]
        rgb[1::3] = row[1::4]
        rgb[2::3] = row[0::4]
        rows.append(0)  # filter: none
        rows += rgb
    return bytes(rows)


def _chunk(kind: bytes, payload: bytes) -> bytes:
    return (struct.pack(">I", len(payload)) + kind + payload
            + struct.pack(">I", zlib.crc32(kind + payload) & 0xFFFFFFFF))


def write_png(path: str | Path, width: int, height: int, pixels: bytes) -> Path:
    """Write BGRA pixels as a PNG file, returned for the caller to report."""
    target = Path(path)
    body = zlib.compress(_rgb_rows(width, height, pixels), 6)
    header_bytes = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    target.write_bytes(b"\x89PNG\r\n\x1a\n"
                       + _chunk(b"IHDR", header_bytes)
                       + _chunk(b"IDAT", body)
                       + _chunk(b"IEND", b""))
    return target


def copy_to_clipboard(width: int, height: int, pixels: bytes) -> None:
    """Put the pixels on the clipboard as a DIB, so any app can paste them.

    The buffer this program holds is top-down (row 0 is the top of the window),
    while a clipboard DIB is bottom-up, so the rows are reversed on the way out.
    Handing top-down pixels to a bottom-up header is what pasted the graphs
    upside down.
    """
    _bind()
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    # Only the 40-byte header: a DIB with trailing palette bytes confuses some
    # paste targets, which read the palette from biClrUsed and land mid-image.
    info = header(width, height)
    info.biHeight = height  # DIBs handed to the clipboard are bottom-up
    stride = width * 4
    flipped = b"".join(pixels[y * stride:(y + 1) * stride]
                       for y in range(height - 1, -1, -1))
    data = bytes(info) + flipped
    if not user32.OpenClipboard(None):
        raise CaptureError("another application is holding the clipboard")
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            raise CaptureError("could not allocate clipboard memory")
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            kernel32.GlobalFree(handle)
            raise CaptureError("could not lock clipboard memory")
        try:
            ctypes.memmove(pointer, data, len(data))
        finally:
            kernel32.GlobalUnlock(handle)
        if not user32.SetClipboardData(CF_DIB, handle):
            kernel32.GlobalFree(handle)
            raise CaptureError("the clipboard refused the image")
    finally:
        user32.CloseClipboard()
