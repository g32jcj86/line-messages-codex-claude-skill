"""建立這台電腦的設定，並把辨識模型放到固定位置。已存在的設定不會被覆蓋。"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config"

parser = argparse.ArgumentParser()
parser.add_argument("--db-path", help="登入過多個 LINE 帳號時，指定要用哪一個資料庫")
chosen = parser.parse_args().db_path

for folder in ("data", "logs", "models/ocr"):
    (ROOT / folder).mkdir(parents=True, exist_ok=True)
for name in ("archive-settings", "mcp-access"):
    if not (CONFIG / f"{name}.json").exists():
        shutil.copyfile(CONFIG / f"{name}.example.json", CONFIG / f"{name}.json")

access = json.loads((CONFIG / "mcp-access.json").read_text(encoding="utf-8-sig"))
if chosen or not access["db_path"]:
    folder = Path(os.environ["LOCALAPPDATA"]) / "LINE/Data/db"
    found = [Path(chosen)] if chosen else [p for p in folder.glob("qwdb*.edb") if re.fullmatch(r"qwdb[0-9a-fA-F]+\.edb", p.name)]
    if len(found) != 1 or not found[0].is_file():
        raise SystemExit(f"找到 {len(found)} 個 LINE 資料庫。請先登入電腦版 LINE；有多個帳號時，用 -DbPath 指定 {folder} 裡的檔案。")
    access["db_path"] = str(found[0])
    (CONFIG / "mcp-access.json").write_text(json.dumps(access, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

package = Path(importlib.util.find_spec("rapidocr").origin).parent
for model in json.loads((CONFIG / "ocr-models.json").read_text(encoding="utf-8")):
    source = next(package.rglob(model["name"]))
    if hashlib.sha256(source.read_bytes()).hexdigest() != model["sha256"]:
        raise SystemExit(f"辨識模型 {model['name']} 的內容不符")
    shutil.copyfile(source, ROOT / "models/ocr" / model["name"])
print("設定與辨識模型已就緒")
