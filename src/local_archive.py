"""把已選聊天室的本機 LINE 訊息增量存進封存資料庫；只寫入有變的資料。"""
import argparse
from contextlib import closing
import ctypes
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time

from archive_assets import cache_time, keep_sent_files, obj, reactions, save_assets
from line_source import connect, find_key, read_names
from sync_control import complete_requests, pending_requests

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config/archive-settings.json"
ARCHIVE = ROOT / "data"
DATABASE = ARCHIVE / "messages.sqlite"
STATUS = ROOT / "logs/status.json"
DAY = 86400000
RECENT = 2 * DAY
FIELDS = ("_id", "_chatId", "_from", "_createdTime", "_text", "_contentType", "_contentMetadata", "_contentInfo",
          "_rev", "_type", "_status", "_eventInfo", "_reactions", "_reactionStatus")

SCHEMA = """
CREATE TABLE IF NOT EXISTS _message (
  _id TEXT PRIMARY KEY, _chatId TEXT NOT NULL, _from TEXT, _createdTime INTEGER, _text TEXT, _contentType INTEGER,
  _contentMetadata TEXT, _contentInfo TEXT, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
  source_present INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS _contact (_mid TEXT PRIMARY KEY, _displayName TEXT, _displayNameOverridden TEXT);
CREATE TABLE IF NOT EXISTS _groupChat (_chatMid TEXT PRIMARY KEY, _chatName TEXT);
CREATE TABLE IF NOT EXISTS archive_chats (
  chat_id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, synced_at INTEGER, local_count INTEGER);
CREATE TABLE IF NOT EXISTS chat_catalog (chat_id TEXT PRIMARY KEY, name TEXT, type TEXT);
CREATE TABLE IF NOT EXISTS sync_marks (chat_id TEXT PRIMARY KEY, last_rowid INTEGER NOT NULL, full_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS message_state (
  message_id TEXT PRIMARY KEY, current_hash TEXT NOT NULL, current_version INTEGER NOT NULL, state TEXT NOT NULL,
  is_self INTEGER, sender_name TEXT, source_revision TEXT, source_type TEXT, source_status TEXT,
  observed_at INTEGER NOT NULL, last_verified_at INTEGER, missing_since INTEGER, evidence TEXT);
CREATE TABLE IF NOT EXISTS message_versions (
  message_id TEXT NOT NULL, version INTEGER NOT NULL, snapshot TEXT NOT NULL, content_hash TEXT NOT NULL,
  observed_at INTEGER NOT NULL, PRIMARY KEY(message_id,version));
CREATE TABLE IF NOT EXISTS message_events (
  event_id INTEGER PRIMARY KEY AUTOINCREMENT, message_id TEXT NOT NULL, event_type TEXT NOT NULL,
  observed_at INTEGER NOT NULL, evidence TEXT);
CREATE TABLE IF NOT EXISTS message_reactions (message_id TEXT PRIMARY KEY, payload TEXT NOT NULL, observed_at INTEGER);
CREATE TABLE IF NOT EXISTS attachments (
  message_id TEXT, source_field TEXT, relative_path TEXT, sha256 TEXT, kind TEXT, status TEXT,
  PRIMARY KEY(message_id,source_field));
CREATE TABLE IF NOT EXISTS attachment_versions (
  message_id TEXT NOT NULL, source_field TEXT NOT NULL, sha256 TEXT NOT NULL, relative_path TEXT NOT NULL,
  kind TEXT NOT NULL, observed_at INTEGER NOT NULL, PRIMARY KEY(message_id,source_field,sha256));
CREATE TABLE IF NOT EXISTS media_sync (message_id TEXT PRIMARY KEY, state TEXT NOT NULL, attempted_at INTEGER);
CREATE TABLE IF NOT EXISTS media_items (
  message_id TEXT PRIMARY KEY, kind TEXT, relative_path TEXT, duration_seconds REAL, state TEXT);
CREATE TABLE IF NOT EXISTS stickers (message_id TEXT PRIMARY KEY, relative_path TEXT);
CREATE TABLE IF NOT EXISTS message_emojis (
  message_id TEXT, version INTEGER, start_utf16 INTEGER, end_utf16 INTEGER, relative_path TEXT, alt TEXT,
  PRIMARY KEY(message_id,version,start_utf16));
CREATE TABLE IF NOT EXISTS image_ocr (
  image_hash TEXT PRIMARY KEY, model_id TEXT, text TEXT, state TEXT, lines TEXT, updated_at INTEGER, error_type TEXT);
CREATE TABLE IF NOT EXISTS message_ocr (message_id TEXT PRIMARY KEY, text TEXT);
CREATE INDEX IF NOT EXISTS history_events_message ON message_events(message_id,event_id);
CREATE INDEX IF NOT EXISTS message_scan ON _message(_chatId,_createdTime,_id,_contentType,_text);
CREATE INDEX IF NOT EXISTS message_changes ON message_state(message_id) WHERE state!='normal' OR current_version>1;
"""


def load_config():
    config = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    for key in ("chat_names", "chat_name_keywords"):
        config[key] = list(dict.fromkeys(name.strip() for name in config.get(key, [])))
    return config


def chat_enabled(config, name):
    return name in config["chat_names"] or any(
        word.casefold() in name.casefold() for word in config["chat_name_keywords"])


def open_archive(path=None):
    db = sqlite3.connect(path or DATABASE, timeout=30)
    db.executescript("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA cache_size=-200000;" + SCHEMA)
    if db.execute("PRAGMA user_version").fetchone()[0] < 1:
        # 舊版為每則訊息各存一列空的回應，並把檔案寫得很零碎；清掉後重排一次。
        db.execute("DROP INDEX IF EXISTS archive_chat_time")
        for table in ("sync_checkpoints", "avatars"):
            db.execute(f"DROP TABLE IF EXISTS {table}")
        db.execute("DELETE FROM message_reactions WHERE payload='[]'")
        db.commit()
        db.execute("VACUUM")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("PRAGMA user_version=1")
    if db.execute("PRAGMA user_version").fetchone()[0] < 2:
        # 舊版漏掉沒有記錄位置的縮圖與另存的原圖；重試一次並完整核對。
        db.execute("""UPDATE media_sync SET attempted_at=0 WHERE state!='original_saved' AND message_id IN (
            SELECT _id FROM _message WHERE _contentType=1 AND _contentInfo LIKE '%keyMaterial%')""")
        db.execute("UPDATE sync_marks SET full_at=0")
        db.execute("PRAGMA user_version=2")
        db.commit()
    return db


def warm():
    """循序讀一遍封存檔放進系統快取。傳統硬碟冷讀一頁訊息要數秒，讀過之後是幾毫秒。"""
    with open(DATABASE, "rb") as file:
        while file.read(1 << 24):
            pass


def write_status(data):
    temp = STATUS.with_suffix(".tmp")
    temp.write_text(json.dumps({**data, "updated_at_ms": int(time.time() * 1000)}, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    os.replace(temp, STATUS)


def config_signature(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def snapshot(row):
    """訊息內容快照；不含媒體金鑰、電話或本機路徑。"""
    result = {"text": row["_text"], "content_type": row["_contentType"],
              "sender_id": row["_from"], "sent_at_ms": row["_createdTime"]}
    if row["_contentType"] == 1:
        metadata = obj(row["_contentMetadata"])
        result["media_identity"] = {key: metadata.get(key) for key in ("OID", "FILE_SIZE", "MEDIA_CONTENT_INFO")}
    encoded = json.dumps(result, ensure_ascii=False, sort_keys=True)
    return encoded, hashlib.sha256(encoded.encode()).hexdigest()


def unsend_evidence(row):
    """只接受明確的結構化收回標記，不以文字或未知狀態碼推測。"""
    if "UNSENT" in (row["_contentMetadata"] or "") and obj(row["_contentMetadata"]).get("UNSENT") is True:
        return '{"UNSENT": true}'
    if "unsen" in (row["_eventInfo"] or ""):
        event = obj(row["_eventInfo"])
        for key in ("eventType", "event_type"):
            if event.get(key) in ("unsend", "message_unsent"):
                return json.dumps({key: event[key]})
    return None


def raw_key(row):
    return hash((row["_contentMetadata"], row["_contentInfo"], row["_from"], row["_createdTime"]))


KNOWN = """SELECT m._id,s.current_hash,s.current_version,s.state,s.source_revision,
    m._contentMetadata,m._contentInfo,m._from,m._createdTime FROM _message m JOIN message_state s ON s.message_id=m._id """


def known_rows(db, where, args):
    return {r[0]: (r[1], r[2], r[3], r[4], hash(r[5:9])) for r in db.execute(KNOWN + where, args)}


def store(db, row, old, encoded, digest, now, own_mid, contacts):
    """寫入一則新增或有變的訊息，並記下觀察到的異動。"""
    identity, revision = row["_id"], None if row["_rev"] is None else str(row["_rev"])
    event = lambda kind, evidence: db.execute(
        "INSERT INTO message_events(message_id,event_type,observed_at,evidence) VALUES (?,?,?,?)",
        (identity, kind, now, evidence))
    before, version, state, old_revision = old[:4] if old else (None, 1, "normal", None)
    if old and before != digest and version == 1 and row["_contentType"] == 1:
        # 舊版快照沒有媒體識別；只補上欄位，不當成編輯。
        base = json.loads(db.execute("SELECT snapshot FROM message_versions WHERE message_id=? AND version=1",
                                     (identity,)).fetchone()[0])
        current = json.loads(encoded)
        if "media_identity" not in base and base == {k: v for k, v in current.items() if k != "media_identity"}:
            db.execute("UPDATE message_versions SET snapshot=?,content_hash=? WHERE message_id=? AND version=1",
                       (encoded, digest, identity))
            before = digest
    if old and before != digest:
        version, state = version + 1, "edited"
        event("content_changed", "observed_content_difference")
        if row["_contentType"] == 1:
            db.execute("DELETE FROM attachments WHERE message_id=?", (identity,))
            db.execute("DELETE FROM media_sync WHERE message_id=?", (identity,))
    else:
        if state == "source_missing":
            state = "edited" if version > 1 else "normal"
            event("source_reappeared", "present_in_source_snapshot")
        if old_revision is not None and revision is not None and revision != old_revision:
            event("revision_changed", json.dumps({"before": old_revision, "after": revision}))
            if state == "normal":
                state = "revision_observed"
    if row["_contentType"] == 1:
        # 圖片路徑可能剛補上，下次要重試已經存在的檔案。
        db.execute("UPDATE media_sync SET attempted_at=0 WHERE message_id=? AND state!='original_saved'", (identity,))
    evidence = unsend_evidence(row)
    if evidence:
        if not old or old[2] != "unsent":
            event("unsent_confirmed", evidence)
        state = "unsent"
    db.execute("""INSERT INTO _message VALUES (?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(_id) DO UPDATE SET
        _from=excluded._from,_createdTime=excluded._createdTime,_text=excluded._text,_contentType=excluded._contentType,
        _contentMetadata=excluded._contentMetadata,_contentInfo=excluded._contentInfo,last_seen=excluded.last_seen,
        source_present=1""", (*(row[key] for key in FIELDS[:8]), now, now))
    db.execute("INSERT OR IGNORE INTO message_versions VALUES (?,?,?,?,?)", (identity, version, encoded, digest, now))
    sender, text = row["_from"], lambda value: None if value is None else str(value)
    db.execute("""INSERT INTO message_state VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?) ON CONFLICT(message_id) DO UPDATE SET
        current_hash=excluded.current_hash,current_version=excluded.current_version,state=excluded.state,
        is_self=COALESCE(excluded.is_self,is_self),sender_name=COALESCE(excluded.sender_name,sender_name),
        source_revision=excluded.source_revision,source_type=excluded.source_type,source_status=excluded.source_status,
        observed_at=excluded.observed_at,last_verified_at=excluded.last_verified_at,missing_since=NULL,
        evidence=excluded.evidence""",
        (identity, digest, version, state, int(sender == own_mid) if sender and own_mid else None, contacts.get(sender),
         revision, text(row["_type"]), text(row["_status"]), now, now, evidence))


def sync_chat(source, db, chat_id, now, own_mid, contacts):
    """近 48 小時與新增列每輪核對；整個聊天室每天核對一次。傳回 (新增數, 是否完整核對)。"""
    mark = db.execute("SELECT last_rowid,full_at FROM sync_marks WHERE chat_id=?", (chat_id,)).fetchone()
    full = not mark or now - mark[1] >= DAY
    newest = next(iter(source.execute("SELECT MAX(_createdTime) AS t FROM _message WHERE _chatId=?", (chat_id,))))["t"]
    since = -1 if full else (newest or now) - RECENT
    where, args = ("", ()) if full else (" AND (rowid>? OR _createdTime>=?)", (mark[0], since))
    query = f"SELECT rowid AS n,{','.join(FIELDS)} FROM _message WHERE _chatId=?{where}"
    known = known_rows(db, "WHERE m._chatId=? AND m._createdTime>=?", (chat_id, since))
    held = dict(db.execute("""SELECT r.message_id,r.payload FROM _message m CROSS JOIN message_reactions r
        ON r.message_id=m._id WHERE m._chatId=? AND m._createdTime>=?""", (chat_id, since)))
    added, last_rowid = 0, mark[0] if mark else 0
    with db:
        for row in source.execute(query, (chat_id, *args)):
            identity, last_rowid = row["_id"], max(last_rowid, row["n"])
            old = known.pop(identity, None) or (not full and known_rows(db, "WHERE m._id=?", (identity,)).get(identity))
            encoded, digest = snapshot(row)
            if not (old and old[0] == digest and old[4] == raw_key(row) and old[2] != "source_missing"
                    and old[3] == (None if row["_rev"] is None else str(row["_rev"]))
                    and (old[2] == "unsent" or not unsend_evidence(row))):
                store(db, row, old, encoded, digest, now, own_mid, contacts)
                added += not old
            payload = reactions(row["_reactions"], row["_reactionStatus"], ROOT)
            if payload != held.pop(identity, None):
                if payload:
                    db.execute("INSERT OR REPLACE INTO message_reactions VALUES (?,?,?)", (identity, payload, now))
                else:
                    db.execute("DELETE FROM message_reactions WHERE message_id=?", (identity,))
        for identity, old in known.items():
            if old[2] not in ("source_missing", "unsent"):
                db.execute("""UPDATE message_state SET state='source_missing',missing_since=?,last_verified_at=?,
                    evidence='not_present_in_source_snapshot' WHERE message_id=?""", (now, now, identity))
                db.execute("UPDATE _message SET source_present=0 WHERE _id=?", (identity,))
                db.execute("INSERT INTO message_events(message_id,event_type,observed_at,evidence) VALUES (?,?,?,?)",
                           (identity, "source_missing", now, "not_present_in_source_snapshot"))
        if full or last_rowid != mark[0]:
            db.execute("INSERT OR REPLACE INTO sync_marks VALUES (?,?,?)", (chat_id, last_rowid, now if full else mark[1]))
    return added, full


def sync_once(source, config, db, opened_after=None):
    now = int(time.time() * 1000)
    catalog, contacts, own_mid = read_names(source)
    names = [name for _, name, _ in catalog]
    wanted = list(dict.fromkeys(config["chat_names"] + [name for name in names if chat_enabled(config, name)]))
    chats = [item for item in catalog if item[1] in wanted and names.count(item[1]) == 1]
    unresolved = [{"name": name, "reason": "ambiguous" if name in names else "not_found"}
                  for name in wanted if names.count(name) != 1]
    with db:
        if catalog != db.execute("SELECT * FROM chat_catalog ORDER BY chat_id").fetchall():
            db.execute("DELETE FROM chat_catalog")
            db.executemany("INSERT INTO chat_catalog VALUES (?,?,?)", catalog)
    saved = dict(db.execute("SELECT chat_id,local_count FROM archive_chats"))
    progress = [{"chat_id": key, "name": name, "type": kind, "stage": "waiting", "processed": 0, "total": None,
                 "saved": saved.get(key, 0)} for key, name, kind in chats]
    inserted, any_full = 0, False
    for (chat_id, name, kind), item in zip(chats, progress):
        item["stage"] = "reconcile"
        write_status({"state": "syncing", "chat_progress": progress})
        added, full = sync_chat(source, db, chat_id, now, own_mid, contacts)
        inserted, any_full = inserted + added, any_full or full
        item["saved"] = (db.execute("SELECT COUNT(*) FROM _message WHERE _chatId=?", (chat_id,)).fetchone()[0]
                         if full else item["saved"] + added)
        with db:
            db.execute("INSERT OR REPLACE INTO archive_chats VALUES (?,?,?,?,?)", (chat_id, name, kind, now, item["saved"]))
            if kind == "group":
                db.execute("INSERT OR REPLACE INTO _groupChat VALUES (?,?)", (chat_id, name))
        item["stage"] = "media"
    with db:
        senders = [r[0] for r in db.execute("SELECT DISTINCT _from FROM _message WHERE _from IS NOT NULL")] if any_full else [
            r[0] for r in db.execute("SELECT _mid FROM _contact")]
        db.executemany("""INSERT INTO _contact VALUES (?,?,NULL) ON CONFLICT(_mid) DO UPDATE SET _displayName=excluded._displayName
            WHERE _displayName IS NOT excluded._displayName""", [(mid, contacts.get(mid) or mid) for mid in senders])
    write_status({"state": "syncing", "chat_progress": progress})
    save_assets(db, ROOT, 0 if any_full else now - 7 * DAY, now, config["save_images"], opened_after)
    for item in progress:
        item["stage"] = "complete"
    count = lambda sql: dict(db.execute(sql))
    write_status({
        "state": "running", "chat_progress": progress, "unresolved": unresolved, "new_messages": inserted,
        "chats": [dict(zip(("chat_id", "name", "type", "synced_at_ms", "local_count"), row))
                  for row in db.execute("SELECT * FROM archive_chats") if chat_enabled(config, row[1])],
        "attachments": count("SELECT kind,COUNT(*) FROM attachments GROUP BY kind"),
        "media": count("SELECT state,COUNT(*) FROM media_sync GROUP BY state"),
        "coverage": "observed_local_rows_only", "sync_mode": "full" if any_full else "incremental",
        "poll_seconds": config["poll_seconds"], "next_sync_at_ms": now + config["poll_seconds"] * 1000,
        "config_signature": config_signature(config)})


def start_ocr(db):
    from local_ocr import PENDING, parameters
    if db.execute(f"SELECT EXISTS({PENDING})", parameters()).fetchone()[0]:
        subprocess.Popen([ROOT / "runtime/python/pythonw.exe", "-X", "utf8", ROOT / "src/local_ocr.py"], cwd=ROOT,
                         creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)


def run_worker(once=False):
    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW(None, False, "Local\\LineMessageArchive")
    if kernel.GetLastError() == 183:
        return
    db, key, done, full_due, opened = open_archive(), None, None, 0, time.time() * 1000 - DAY
    warm()
    db_path = json.loads((ROOT / "config/mcp-access.json").read_text(encoding="utf-8-sig"))["db_path"]
    while True:
        config = load_config()
        try:
            if config["enabled"]:
                # LINE 的資料庫和圖片快取都沒動過、設定也沒變，就沒有事要做。
                files = [Path(db_path), Path(db_path + "-wal")]
                current = [(f.stat().st_size, f.stat().st_mtime_ns) for f in files if f.exists()], cache_time(db), config
                if once or current != done or time.time() > full_due:
                    key = key or find_key(db_path)
                    started = time.time() * 1000
                    with closing(connect(db_path, key)) as source:
                        sync_once(source, config, db, opened)
                    opened = started
                    done, full_due = current, time.time() + DAY / 1000
                    if config.get("ocr_enabled", True):
                        start_ocr(db)
                elif time.time() - STATUS.stat().st_mtime > 60:
                    # 確認過沒有新內容，只更新時間。
                    write_status(json.loads(STATUS.read_text(encoding="utf-8")))
                complete_requests({"state": "synced", "completed_at_ms": int(time.time() * 1000)})
            else:
                write_status({"state": "paused"})
                complete_requests({"state": "paused", "message": "背景記錄已暫停，使用已保存資料"})
        except Exception as error:
            # 不記錄例外內容，避免寫出聊天文字或金鑰。
            key = None
            write_status({"state": "retrying", "error_type": type(error).__name__})
            complete_requests({"state": "failed", "error_type": type(error).__name__,
                               "message": "同步未完成，本次使用已保存資料"})
        if once:
            break
        for _ in range(config["poll_seconds"]):
            if pending_requests():
                break
            if config["enabled"] and config["save_images"]:
                keep_sent_files(ROOT)
            time.sleep(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    run_worker(parser.parse_args().once)
