"""Manage a user-level login shortcut and the local opt-in watcher."""
import argparse
from pathlib import Path
import subprocess
import sys
import time
import win32com.client
import win32event
import win32api
import pywintypes
import auto_review as auto


def running():
    try:
        h = win32event.OpenMutex(0x100000, False, "Local\\CodexPredictionReaderV2")
    except pywintypes.error as e:
        if e.winerror == 2:
            return False
        raise
    win32api.CloseHandle(h)
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("enable","disable","status"))
    ap.add_argument("--use-original-settings", action="store_true",
                    help="Allow already full-access editing turns to retain the matching local CLI settings")
    args = ap.parse_args()
    wsh = win32com.client.Dispatch("WScript.Shell")
    shortcut = Path(wsh.SpecialFolders("Startup")) / "Codex Prediction Reader.lnk"
    py = Path(sys.executable).with_name("pythonw.exe")
    script = Path(auto.__file__).resolve()
    folder = auto.ROOT
    folder.mkdir(parents=True, exist_ok=True)
    stop = folder / "stop"
    inherit = folder / "use-original-settings"
    if shortcut.exists():
        link = wsh.CreateShortcut(str(shortcut))
        if str(script).casefold() not in link.Arguments.casefold():
            raise RuntimeError("同名启动项已存在，请检查原路径。")
    if args.action == "disable":
        stop.touch()
        shortcut.unlink(missing_ok=True)
        inherit.unlink(missing_ok=True)
        for _ in range(60):
            if not running():
                break
            time.sleep(.2)
    if args.action == "enable":
        if not py.is_file() or not auto.EXE.is_file():
            raise RuntimeError("未找到 pythonw 或 Codex CLI。")
        if args.use_original_settings:
            inherit.touch()
        else:
            inherit.unlink(missing_ok=True)
        stop.unlink(missing_ok=True)
        link = wsh.CreateShortcut(str(shortcut))
        link.TargetPath = str(py)
        link.Arguments = '-X utf8 -B "' + str(script) + '"'
        link.WorkingDirectory = str(script.parent)
        link.Description = "Codex 输入预测单次纠错"
        link.WindowStyle = 7
        link.Save()
        if not running():
            proc = subprocess.Popen([str(py), "-X","utf8","-B",str(script)],
                cwd=script.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(40):
                if running() or proc.poll() is not None:
                    break
                time.sleep(.2)
            if not running():
                shortcut.unlink(missing_ok=True)
                raise RuntimeError("启动失败，已撤销启动项。")
    print("正在监听" if running() else "未运行")
    print("已设置登录启动" if shortcut.exists() else "未设置登录启动")
    print("符合条件的原任务沿用已有设置" if inherit.exists() else "最多工作区写入")
    print("状态目录", folder)


if __name__ == "__main__":
    main()
