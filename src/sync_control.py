"""以本機檔案佇列要求背景服務同步，不開放網路連接埠。"""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
REQUESTS = ROOT / "logs/sync-requests"
RESULTS = ROOT / "logs/sync-results"


def pending_requests():
    if not REQUESTS.exists():
        return []
    return sorted(path for path in REQUESTS.glob("*.json")
                  if re.fullmatch(r"[0-9a-f]{32}\.json", path.name))[:100]


def complete_requests(result):
    RESULTS.mkdir(parents=True, exist_ok=True)
    for request in pending_requests():
        target = RESULTS / request.name
        temp = target.with_suffix(".tmp")
        temp.write_bytes(json.dumps(result, ensure_ascii=False).encode())
        os.replace(temp, target)
        request.unlink(missing_ok=True)
    # 僅清理已完成的同步回執，不刪除任何聊天紀錄。
    cutoff = time.time() - 86400
    for target in RESULTS.glob("*.json"):
        if target.stat().st_mtime < cutoff:
            target.unlink(missing_ok=True)


def request_sync(timeout=90, *, wait=True):
    REQUESTS.mkdir(parents=True, exist_ok=True)
    request_id = uuid.uuid4().hex
    request = REQUESTS / (request_id + ".json")
    temp = request.with_suffix(".tmp")
    temp.write_bytes(json.dumps({"requested_at_ms": int(time.time() * 1000)}).encode())
    os.replace(temp, request)
    # 啟動已安裝的獨立背景工作；若已執行，排程會保留現有單一程序。
    executable = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32/schtasks.exe"
    try:
        subprocess.run([str(executable), "/Run", "/TN", "LINE Message Archive"],
                       capture_output=True, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        pass
    if not wait:
        return {"state": "queued", "message": "已排入背景同步，資料較多時需要一些時間"}
    result_path = RESULTS / request.name
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
            result_path.unlink(missing_ok=True)
            return result
        except (OSError, ValueError):
            time.sleep(0.25)
    # 保留請求供背景服務稍後處理，查詢端可先使用既有紀錄。
    return {"state": "timeout", "requested_at_ms": int(time.time() * 1000),
            "message": "同步未於期限內完成，本次使用已保存資料"}
