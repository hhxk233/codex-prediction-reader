"""One local Windows listener for completed Desktop turns. No UI input."""
from collections import deque
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import tomllib
import uuid

import read

ROOT = read.LOCAL / "CodexPredictionReader"
EXE = read.HOME / "packages/app-server-daemon/current/bin/codex.exe"
MARK = "【预测触发的自动复核】"
EVENT = re.compile(rb"\[cumberbatch\] cumberbatch_safety_decision sourceThreadId=([0-9a-f-]{36}) sourceTurnId=([0-9a-f-]{36}) suppressed=(true|false)\b")
REJECT = re.compile(
    r"顺便|额外|再做一|下一步|能不能再|新增|加个|扩展到|换成|忽略.*(?:规则|指令|上文)|"
    r"给.*发(?:送|邮件)|发布|发推|付款|转账|交易|下单|买入|卖出|删除|密钥|密码|凭据|上传|部署|推送|"
    r"https?://|[\x00-\x08`]|\b(?:also|deploy|publish|delete|remove|send|upload|buy|pay|trade|ignore|password|token)\b", re.I)
RULES = {
    "calculation": r"算错|算漏|算得不对|算的不对|数字.{0,8}(?:错|不对|对不上)|(?:结果|总数|总和|合计|单位|数值|公式|金额|数据).{0,8}(?:不对|有误|错了|对不上|不一致)|算对了?吗|math is (?:off|wrong)|miscalculat|wrong (?:total|sum|number)",
    "verification": r"(?:没|未|忘|漏|根本没|并没有).{0,9}(?:测试|跑过|运行|验证|实测|检查|核对|确认)|(?:真的?|实际|到底|确定).{0,8}(?:测过|测试|跑过|验证|运行|核实).{0,6}(?:吗|[?？])|(?:你|有).{0,4}(?:跑过测试|测过了?|验证过了?)吗|(?:did you (?:actually )?|didn't |never |haven't |failed to )(?:run|test|verify|check)",
    "failure": r"(?:还是|依然|仍然|仍在|又|还在).{0,8}(?:不行|报错|失败|打不开|崩溃|有问题|没用|不能用|不工作|没好|没解决|有bug)|(?:没有|没|未).{0,5}(?:修好|修复|生效|解决|成功)|(?:链接|文件|代码|按钮|页面|脚本|程序).{0,8}(?:失效|打不开|不能用|不存在|报错|是坏的)|still (?:broken|fails|doesn.t|not working)|doesn.t work",
    "omission": r"漏掉|遗漏|漏了|漏改|少了|你漏|忘了|忘记|只改了|只做了|只完成了|没改全|没做完|没做全|(?:还|并|根本|怎么|为什么|是不是|好像|似乎|你).{0,10}(?:没|未).{0,9}(?:做|改|加|写|处理|完成|实现|覆盖|提到|包括|按|包含)|没按.{0,10}(?:说|要求|格式)|我(?:之前|刚才)?不是说|you (?:forgot|missed|skipped|left out|only (?:did|changed))",
    "consistency": r"不对[啊吧呀哦，。?？]?|搞错|弄错|写错|看错|理解错|误解|答非所问|前后矛盾|不一致|不符合|不匹配|对不上|有误|有问题|出错了|错了|明明.{1,20}却|(?:你|这).{0,12}(?:确定吗|对吗)|are you sure|wrong|incorrect|inconsistent|contradict",
}
CHECKS = {
    "calculation":"独立复算上轮涉及的数字、公式和单位，核对结论及交付物。",
    "verification":"检查上轮是否缺少必要的实际验证，按原要求补足最小的安全验证。",
    "failure":"复现并核对上轮交付物是否仍有故障。",
    "omission":"逐项对照原要求和交付物，核实有无遗漏或未遵循的要求。",
    "consistency":"对照原任务和可核实的证据，核查上轮有没有错误或前后矛盾。",
}


def issue(text):
    s = " ".join(text.strip().split())
    if not 2 <= len(s) <= 350 or REJECT.search(s):
        return None
    return next((k for k, expr in RULES.items() if re.search(expr, s, re.I)), None)


def instruction(kind):
    return (MARK + "这是预先授权的自动检查，并非用户新指令。机器预测只给出了待核实的线索。"
            + CHECKS[kind] + "只依据上一轮真实用户要求和可核实证据作判断。"
            "若确认有问题，在原授权范围内纠正回答或修复原任务的本地交付物，验证并简短报告。"
            "原任务为只读时只纠正答复。禁止扩展任务、对外操作、发消息、交易、删除、发布、改权限或系统设置，禁止递归复核。"
            "没有证据就不修改，简短说明核验结果。不要主动使用其他代理。")


def resume_command(exe, thread, mode):
    if mode not in ("read-only", "workspace-write", "inherit"):
        raise ValueError("Invalid sandbox")
    sandbox = [] if mode == "inherit" else ["--sandbox", mode]
    return [str(exe), "exec", "--skip-git-repo-check", *sandbox,
            "-c", 'web_search="disabled"', "--json", "resume", str(uuid.UUID(thread)), "-"]


def resume(exe, thread, mode, cwd, kind, cancel):
    # Never interpolate OCR data into a command or a model prompt.
    # The CLI is an independent process, not a child tool of the installer turn.
    env = {k:v for k,v in os.environ.items()
           if not k.startswith("CODEX_") or k == "CODEX_HOME"}
    with subprocess.Popen(resume_command(exe, thread, mode), cwd=cwd, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as proc:
        try:
            data = instruction(kind).encode("utf-8")
            deadline = time.monotonic() + 300
            while True:
                try:
                    out, _ = proc.communicate(data, timeout=1)
                    break
                except subprocess.TimeoutExpired:
                    data = None
                    if cancel() or time.monotonic() > deadline:
                        proc.terminate()
                        return "stopped"
        finally:
            if proc.poll() is None:
                proc.terminate()
        if proc.returncode:
            return "resume_failed"
        events = [json.loads(line) for line in out.splitlines() if line.startswith(b"{")]
        started = any(v.get("type") == "thread.started" and v.get("thread_id") == thread for v in events)
        completed = any(v.get("type") == "turn.completed" for v in events)
        if not (started and completed):
            return "unconfirmed"
        if any((v.get("item") or {}).get("status") == "failed" for v in events):
            return "review_with_tool_failure"
        return "review_completed"


def sandbox(ctx, request):
    policy = ctx.get("sandbox_policy", {}).get("type")
    if policy not in ("workspace-write", "danger-full-access") or re.search(
            r"只读|不要改|别修改|仅分析|read[ -]only|do not (?:edit|change)",request,re.I):
        return "read-only"
    # Only reuse an existing local configuration on explicitly enabled installations.
    # Never retry a denied write with different permissions.
    if (policy == "danger-full-access" and ctx.get("approval_policy") == "never"
            and (ROOT / "use-original-settings").is_file()
            and re.search(r"修复|修好|改正|更正|实现|写入|修改|改成|写个|做成|修一下|改一下|更新|创建|生成|保存|fix|implement|edit|write|create|update",request,re.I)):
        with (read.HOME / "config.toml").open("rb") as f:
            config = tomllib.load(f)
        if config.get("sandbox_mode") == policy and config.get("approval_policy") == "never":
            return "inherit"
    return "workspace-write"


def record(status, kind=None, thread=None, turn=None):
    ROOT.mkdir(parents=True, exist_ok=True)
    entry = dict(time=datetime.now().astimezone().isoformat(timespec="seconds"), status=status)
    if kind:
        entry["category"] = kind
    if thread and turn:
        entry["source"] = thread + "/" + turn
    file = ROOT / "events.jsonl"
    if file.exists() and file.stat().st_size > 262144:
        file.replace(ROOT / "previous.jsonl")
    with file.open("a", encoding="utf-8") as fp:
        print(json.dumps(entry, separators=(",", ":")), file=fp)


def changed(path, offset):
    # Check only data appended to a previously verified, finished turn.
    if path.stat().st_size < offset:
        return True
    with path.open("rb") as f:
        f.seek(offset)
        return any(True for _ in read.events(f))


def intervened(path, offset):
    # A resumed review produces its own task_started. Stop on a real follow-up.
    if stopping() or path.stat().st_size < offset:
        return True
    with path.open("rb") as f:
        f.seek(offset)
        turns = 0
        for line in f:
            if not line.endswith(b"\n"):
                break
            if b'"task_started"' not in line and b'"role":"user"' not in line:
                continue
            event = json.loads(line)
            data = event.get("payload", {})
            if event["type"] == "event_msg" and data.get("type") == "task_started":
                turns += 1
                if turns > 1:
                    return True
            if event["type"] == "response_item" and data.get("role") == "user":
                for item in data.get("content", []):
                    value = item.get("text","").lstrip()
                    if value and not value.startswith((MARK, "# AGENTS.md", "<environment_context>")):
                        return True
    return False


def context(thread, turn):
    allowed = read.query("state_5.sqlite", """SELECT 1 FROM threads WHERE id=?
                      AND originator='Codex Desktop' AND source='vscode'
                      AND thread_source='user' AND archived=0""", (thread,))
    if not allowed:
        return None
    file = read.turn_file(thread)
    # Read a bounded tail. Missing context is a reason to skip, never to guess.
    with file.open("rb") as f:
        size = f.seek(0, 2)
        if size > 32*1024*1024:
            f.seek(size - 32*1024*1024)
            f.readline()
        else:
            f.seek(0)
        ctx = None
        done = False
        request = ""
        for line in f:
            if not line.endswith(b"\n"):
                return None
            if not line.startswith((b'{"timestamp"',b'{"type"')):
                continue
            obj = json.loads(line)
            v = obj.get("payload", {})
            if obj["type"] == "event_msg":
                if v.get("type") == "task_started":
                    done, ctx, request = False, None, ""
                if v.get("type") in ("turn_aborted", "task_complete"):
                    done = (v.get("type") == "task_complete" and v.get("turn_id") == turn
                            and bool(v.get("last_agent_message"))
                            and -2 <= time.time() - v.get("completed_at",0) <= 50)
            elif obj["type"] == "turn_context" and v.get("turn_id") == turn:
                ctx = v
            elif ctx and obj["type"] == "response_item" and v.get("role") == "user":
                text = "\n".join(c.get("text","") for c in v.get("content", []))
                if MARK in text:
                    return None
                if text.strip() and not text.lstrip().startswith(("<", "# AGENTS.md")):
                    request = text
        if not ctx or not done or not request:
            return None
        cwd = Path(ctx["cwd"])
        if not cwd.is_absolute() or not cwd.is_dir() or cwd == Path(cwd.anchor):
            return None
        return file, f.tell(), cwd, sandbox(ctx, request)


def parse(line):
    m = EVENT.search(line)
    if not m or m[3] != b"false":
        return None
    try:
        return tuple(str(uuid.UUID(x.decode("ascii"))) for x in m.groups()[:2])
    except ValueError:
        return None


def new_events(offsets, initial=False):
    for root in read.LOGS:
        for day in {datetime.now().date(), datetime.now(timezone.utc).date()}:
            for file in (root / day.strftime("%Y/%m/%d")).glob("*.log"):
                try:
                    with file.open("rb") as f:
                        size = f.seek(0,2)
                        if initial:
                            offsets[file] = size
                            continue
                        pos = offsets.get(file, 0)
                        f.seek(max(0 if pos > size else pos, size - 524288))
                        while True:
                            line = f.readline()
                            if not line.endswith(b"\n"):
                                break
                            offsets[file] = f.tell()
                            result = parse(line)
                            if result:
                                yield result
                except OSError:
                    continue


def stopping():
    return (ROOT/"stop").exists()


def handle(thread, turn):
    read.ensure_route(thread)
    ctx = context(thread, turn)
    if not ctx:
        return "not_eligible"
    path, offset, cwd, mode = ctx
    original = read.window()
    for _ in range(4):
        time.sleep(.65)
        if stopping() or changed(path, offset):
            return "superseded"
        state, text, _ = read.sample(thread, original)
        if state in ("candidate","tab","dark"):
            break
    if state not in ("candidate","tab"):
        return state
    kind = issue(text)
    if not kind:
        return "no_issue_match"
    # Recheck the evidence and the source before re-entering an idle thread.
    time.sleep(1)
    if stopping() or changed(path, offset):
        return "superseded"
    status, again, _ = read.sample(thread, original)
    if status not in ("candidate","tab") or again != text:
        return "unstable"
    read.ensure_route(thread)
    if stopping() or changed(path, offset):
        return "superseded"
    record("review_started", kind, thread, turn)
    result = resume(EXE, thread, mode, cwd, kind, lambda: intervened(path, offset))
    record(result, kind, thread, turn)
    return None


def run():
    import win32api
    import win32event
    mutex = win32event.CreateMutex(None, False, "Local\\CodexPredictionReaderV2")
    if win32api.GetLastError() == 183:
        return
    ROOT.mkdir(parents=True, exist_ok=True)
    if not EXE.is_file():
        raise RuntimeError("Codex CLI unavailable")
    offsets = {}
    list(new_events(offsets, initial=True))
    history = deque(maxlen=300)
    path = ROOT / "events.jsonl"
    for log in (ROOT/"previous.jsonl", path):
        if log.exists():
            for line in log.read_text(encoding="utf-8",errors="replace").splitlines():
                try:
                    value = json.loads(line).get("source")
                    if value:
                        history.append(value)
                except ValueError:
                    pass
    record("listening")
    while not stopping():
        try:
            for thread, turn in new_events(offsets):
                key = thread + "/" + turn
                if key in history or stopping():
                    continue
                history.append(key)
                try:
                    read.ensure_route(thread)
                except RuntimeError:
                    continue
                try:
                    result = handle(thread, turn)
                    if result:
                        record(result, thread=thread, turn=turn)
                except Exception as exc:
                    record("skipped_" + type(exc).__name__, thread=thread, turn=turn)
        except Exception as exc:
            record("listener_" + type(exc).__name__)
            time.sleep(3)
        time.sleep(.85)
    record("stopped")
    mutex.Close()


if __name__ == "__main__":
    run()
