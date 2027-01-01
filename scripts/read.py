"""A bounded, passive Windows composer reader. Never synthesize input."""
import argparse
import base64
import ctypes
import datetime as dt
import html
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

import numpy as np
from PIL import Image
import win32gui as gui
import win32process
import win32ui

HOME = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex")
LOCAL = Path(os.environ["LOCALAPPDATA"])
LOGS = [LOCAL / "Packages/OpenAI.Codex_2p2nqsd0c76g0/LocalCache/Local/Codex/Logs",
        LOCAL / "Codex/Logs"]


def query(file, sql, args=()):
    con = sqlite3.connect((HOME / file).as_uri() + "?mode=ro", uri=True, timeout=1)
    try:
        row = con.execute(sql, args).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def ensure_route(thread):
    value = query(".codex-global-state.sqlite",
                  "SELECT value FROM settings WHERE key='desktop-last-route-v1'")
    if not value or json.loads(value).get("route") != "/local/" + thread:
        raise RuntimeError("当前对话已切换或无法确认，停止读取。")


def window():
    # Ignore tool windows and overlays. Never choose between two chat windows.
    matches = []
    def collect(h, _):
        if (not gui.IsWindowVisible(h) or gui.IsIconic(h)
                or gui.GetClassName(h) != "Chrome_WidgetWin_1"
                or gui.GetWindowText(h) not in ("ChatGPT", "Codex")
                or gui.GetWindowLong(h, -20) & 0x80):
            return
        pid = win32process.GetWindowThreadProcessId(h)[1]
        buf = ctypes.create_unicode_buffer(2048)
        size = ctypes.c_uint(len(buf))
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel.OpenProcess(0x1000, False, pid))
        if not handle.value:
            return
        try:
            if (kernel.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                    and "windowsapps\\openai.codex_" in buf.value.lower()
                    and Path(buf.value).name.lower() in ("chatgpt.exe", "codex.exe")):
                matches.append((h, pid))
        finally:
            kernel.CloseHandle(handle)
    gui.EnumWindows(collect, None)
    if len(matches) != 1:
        raise RuntimeError("无法唯一确定未最小化的 Codex 主窗口。")
    return matches[0]


def bottom(hwnd):
    # PrintWindow returns physical pixels even with DPI virtualization.
    rect = (ctypes.c_long * 4)()
    if ctypes.windll.dwmapi.DwmGetWindowAttribute(hwnd, 9, rect, 16):
        raise RuntimeError("无法获取窗口尺寸。")
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    scale = ctypes.windll.user32.GetDpiForWindow(hwnd) / 96
    rows = min(h, round(290 * scale))
    if w < 450 or h < 400 or w * h > 45000000:
        raise RuntimeError("窗口尺寸不适用。")
    dc = gui.GetWindowDC(hwnd)
    src = win32ui.CreateDCFromHandle(dc)
    dest = src.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    bmp.CreateCompatibleBitmap(src, w, h)
    old = dest.SelectObject(bmp)
    try:
        if not ctypes.windll.user32.PrintWindow(hwnd, dest.GetSafeHdc(), 3):
            raise RuntimeError("未能读取窗口画面。")
        # The bitmap is top-down. Only the lower band is decoded.
        band = bmp.GetBitmapBits(True)[-4*w*rows:]
        return Image.frombytes("RGB", (w, rows), band, "raw", "BGRX", 0, 1), scale
    finally:
        dest.SelectObject(old)
        gui.DeleteObject(bmp.GetHandle())
        dest.DeleteDC()
        src.DeleteDC()
        gui.ReleaseDC(hwnd, dc)


def locate(img, scale):
    # Locate the long bottom border and its aligned top border in the light theme.
    a = np.asarray(img.convert("L"), dtype=np.int16)
    H, W = a.shape
    px = lambda n: round(n*scale)
    for bottom_y in range(H-px(10), H-px(54), -1):
        r = a[bottom_y]
        edge = (r >= 196) & (r < 248) & (a[bottom_y-px(4)] >= 251)
        ends = np.flatnonzero(np.diff(np.r_[False, edge, False].astype(int)))
        for x1, x2 in zip(ends[::2], ends[1::2]):
            if x2-x1 < px(330) or x2-x1 > px(1020):
                continue
            left, right = x1 + px(28), x2 - px(28)
            y0 = max(0, bottom_y - px(246))
            part = a[y0:bottom_y-px(87), left:right]
            borders = np.flatnonzero(((part >= 194) & (part < 248)).mean(axis=1) > .88)
            if not len(borders):
                continue
            top = y0 + int(borders[-1])
            if not px(92) <= bottom_y-top <= px(225):
                continue
            center = (x1+x2)//2
            row = a[top+px(28):top+px(51)].max(axis=0)
            # Use side borders to avoid clipping the beginning of the text.
            l = max(0, x1-px(52))
            r = min(W, x2+px(52))
            li = np.flatnonzero(row[l:x1+px(5)] < 246)
            ri = np.flatnonzero(row[x2-px(5):r] < 246)
            if not len(li) or not len(ri):
                continue
            lo, hi = l+int(li[-1]), x2-px(5)+int(ri[0])
            if abs((lo+hi)//2-center) > px(12):
                continue
            # Require the plus icon in the controls row below the text.
            icon = a[bottom_y-px(41):bottom_y-px(12),lo+px(11):lo+px(43)]
            if (icon < 120).sum() < 12:
                continue
            return img.crop((lo+px(11), top+px(9), hi-px(11), bottom_y-px(56)))
    return None


def ocr(img):
    gray = img.convert("L")
    # Excess whitespace can make Windows OCR drop a short question entirely.
    bounds = gray.point(lambda p: 255 if p < 235 else 0).getbbox()
    if bounds:
        left, top, right, bottom = bounds
        gray = gray.crop((max(0, left-12), max(0, top-14),
                          min(gray.width, right+14), min(gray.height, bottom+14)))
    minimum = max(0, min(gray.getextrema()[0], 205) - 5)
    gray = gray.point(lambda p: min(255, max(0, (p-minimum)*255/(251-minimum))))
    factor = min(1.5, 2800 / gray.width)
    gray = gray.resize((round(gray.width*factor), round(gray.height*factor)), Image.Resampling.LANCZOS)
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    res = subprocess.run([str(ps), "-NoProfile", "-NonInteractive", "-File",
                          str(Path(__file__).with_name("ocr.ps1")), str(gray.width), str(gray.height)],
                         input=gray.tobytes(), capture_output=True, timeout=9,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    if res.returncode:
        raise RuntimeError("系统中文文字识别不可用。")
    text = " ".join(res.stdout.decode("utf-8-sig").split())
    return re.sub(r"(?<=[^\x00-\x7f]) +| +(?=[^\x00-\x7f])", "", text)


def classify(strip, scale):
    if strip is None:
        return "layout", ""
    lum = np.array(strip.convert("L"))
    if (lum < 236).sum() < 15:
        return "empty", ""
    # Do not OCR normal typed text. A thin caret alone is harmless.
    ink = (lum < 86).sum(axis=0)
    if np.count_nonzero(ink > 1) > round(3*scale):
        return "dark", ""
    txt = ocr(strip)
    if not txt:
        return "empty", ""
    if re.fullmatch(r"和Codex一起工作[。…]*|Codex一起工作|跟进消息|Ask Codex.*|Work with Codex.*|或自行撰写回复",
                    txt, re.I):
        return "placeholder", txt
    # A qualified event plus a grey string is only a candidate without a Tab badge.
    match = re.search(r"(?:\s*\[?T\s*a\s*b\]?|⇥)\s*$", txt, re.I)
    if match and match.start() and not re.search('[a-zA-Z]$',txt[:match.start()]):
        return "tab", txt[:match.start()].strip()
    return "candidate", txt


def sample(thread, original):
    ensure_route(thread)
    if window() != original:
        raise RuntimeError("窗口已变化，停止读取。")
    img, scale = bottom(original[0])
    ensure_route(thread)
    strip = locate(img, scale)
    status, text = classify(strip, scale)
    return status, text, strip


def turn_file(thread):
    path = Path(query("state_5.sqlite", "SELECT rollout_path FROM threads WHERE id=?", (thread,)) or ".")
    if not path.is_file() or not path.name.endswith(thread + ".jsonl"):
        raise RuntimeError("未找到本对话的本地记录。")
    return path


def events(stream):
    while True:
        pos = stream.tell()
        line = stream.readline()
        if not line.endswith(b"\n"):
            stream.seek(pos)
            return
        if b'"event_msg"' not in line:
            continue
        item = json.loads(line)
        p = item.get("payload", {})
        if item.get("type") == "event_msg" and p.get("type") in ("task_started","task_complete","turn_aborted"):
            yield p["type"], p.get("turn_id")


def decision(thread, turn, offsets):
    for root in LOGS:
        for day in {dt.date.today(), dt.datetime.now(dt.timezone.utc).date()}:
            for f in (root / day.strftime("%Y/%m/%d")).glob("*.log"):
                with f.open("rb") as fp:
                    size = fp.seek(0,2)
                    start = offsets.get(f, max(0, size-512000))
                    fp.seek(start if start <= size else 0)
                    for line in fp:
                        if (b"[cumberbatch] cumberbatch_safety_decision " in line
                                and ("sourceThreadId="+thread+" ").encode() in line
                                and ("sourceTurnId="+turn+" ").encode() in line):
                            if b"suppressed=false" in line:
                                return True
                            if b"suppressed=true" in line:
                                return False
                    offsets[f] = max(0, fp.tell()-300)
    return None



LABELS = {
    "placeholder": "只看到输入框占位提示，没有读到预测。",
    "empty": "输入框内没有可识别的灰字。",
    "layout": "未匹配到浅色输入框，无法判断是否显示了预测。",
    "dark": "检测到深色文字或其他控件，已跳过，未保存文字。",
    "candidate": "读到了灰字，但没有识别出 Tab 标记。请对照下图核实。",
    "tab": "读到了带 Tab 提示的灰字。以下为本机识别结果，可能有错字。",
}


def write_report(path, msg, text="", strip=None, pending=False):
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    refresh = '<meta http-equiv="refresh" content="3">' if pending else ""
    details = ""
    if text and strip is not None:
        buf = io.BytesIO()
        strip.save(buf, format="PNG")
        image = base64.b64encode(buf.getvalue()).decode("ascii")
        details = ('<h2>识别文字</h2><p id="ocr">'+html.escape(text)+'</p>'
                   '<h2>输入框局部原图</h2><img alt="输入框灰字" src="data:image/png;base64,'+image+'">')
    content = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">{refresh}
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>Codex 输入预测实测</title>
<style>body{{max-width:960px;margin:8vh auto;padding:0 5vw;font:17px/1.65 'Microsoft YaHei',sans-serif;color:#183140}}
h1{{font-size:29px}}h2,small{{font-size:14px;color:#426674}}#ocr{{font-size:23px;overflow-wrap:anywhere}}
img{{max-width:100%;border:1px solid #ccdbe1;border-radius:9px}}main{{border-top:4px solid #14786d}}</style>
<main><h1>Codex 输入预测实测</h1><small>{stamp} · 本机时间</small>
<p id="status">{html.escape(msg)}</p>{details}
<small>仅采样本次对话。没有接受预测，也没有发送消息。</small></main></html>"""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     suffix=".pending", delete=False) as out:
        temp = Path(out.name)
        out.write(content)
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def watch(path, thread, timeout):
    ensure_route(thread)
    original = window()
    with turn_file(thread).open("rb") as f:
        last = None
        for last in events(f):
            pass
        if not last or last[0] != "task_started":
            raise RuntimeError("没有正在进行的回复，未启动采样。")
        turn = last[1]
        write_report(path, "等待本轮回复结束。保持本对话打开，页面会自动刷新。", pending=True)
        deadline = time.monotonic() + timeout
        done = None
        offsets = {}
        attempts = 0
        reason = "没有匹配到本轮预测记录，无法确认是否有预测。"
        while time.monotonic() < deadline:
            ensure_route(thread)
            for kind, key in events(f):
                if key != turn or kind != "task_complete":
                    raise RuntimeError("检测到新一轮对话或本轮被中断，已停止。")
                done = time.monotonic()
                write_report(path, "本轮已结束，正在等待本轮输入预测。", pending=True)
            if done is None:
                time.sleep(.6)
                continue
            if time.monotonic() - done > 30:
                write_report(path, reason)
                return
            allowed = decision(thread, turn, offsets)
            if allowed is False:
                write_report(path, "本轮记录显示预测已被抑制，未读取画面。")
                return
            if allowed is not True:
                time.sleep(.4)
                continue
            time.sleep(.65)
            attempts += 1
            state, text, strip = sample(thread, original)
            ensure_route(thread)
            if list(events(f)):
                raise RuntimeError("对话已继续，本次采样已丢弃。")
            reason = LABELS[state]
            if state in ("candidate", "tab"):
                write_report(path, reason, text, strip)
                return
            if attempts >= 5 or state == "dark":
                write_report(path, reason)
                return
        write_report(path, "等待超时，已退出。")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--after", type=Path, help="New local .html report for this active turn")
    ap.add_argument("--timeout", type=int, default=150, choices=range(15,301), metavar="15..300")
    args = ap.parse_args()
    if not os.environ.get("CODEX_THREAD_ID"):
        ap.error("请在 Codex 本地对话中调用此技能。")
    thread = str(uuid.UUID(os.environ["CODEX_THREAD_ID"]))
    if args.after:
        if args.after.suffix.lower() != ".html":
            ap.error("Choose a new .html file")
        try:
            args.after.touch(exist_ok=False)
        except FileExistsError:
            ap.error("Choose a new .html file")
        try:
            watch(args.after, thread, args.timeout)
        except Exception as exc:
            msg = str(exc) if type(exc) is RuntimeError else "采样无法完成，错误类型为 " + type(exc).__name__
            write_report(args.after, msg)
            return 1
    else:
        state, text, _ = sample(thread, window())
        print(json.dumps({"status":state,"text":text if state in ("tab","candidate") else ""},ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
