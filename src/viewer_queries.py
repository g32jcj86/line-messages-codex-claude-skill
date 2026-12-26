"""檢視器的唯讀查詢；每一頁都是固定次數的查詢。"""
from collections import Counter
import json
from pathlib import Path
import sqlite3

from local_archive import DATABASE, chat_enabled, load_config

LABELS = {1: "[圖片]", 2: "[影片]", 3: "[語音]", 7: "[貼圖]"}
FILE_NAME = """COALESCE(CASE WHEN json_valid(m._contentMetadata) THEN COALESCE(m._contentMetadata->>'FILE_NAME',
    m._contentMetadata->>'fileName',m._contentMetadata->>'filename') END,
    CASE WHEN json_valid(m._contentInfo) THEN m._contentInfo->>'fileName' END,m._text)"""
CHANGED = "SELECT message_id FROM message_state WHERE state!='normal' OR current_version>1"
MODES = {"chats": "1", "changes": f"m._id IN ({CHANGED})",
         "images": "m._id IN (SELECT message_id FROM attachment_versions WHERE kind IN ('original_image','thumbnail_image'))"}
# 只用 message_scan 索引內的欄位，掃描整個聊天室不必讀主表；檔案訊息才回主表取檔名。
SEARCH = f"""(instr(lower(CASE WHEN m._contentType=14 THEN '[檔案] '||COALESCE({FILE_NAME},'未提供檔名')
    WHEN m._text!='' THEN m._text {' '.join(f"WHEN m._contentType={k} THEN '{v}'" for k, v in LABELS.items())}
    ELSE '[其他訊息]' END),lower(:query)) AND m._id NOT IN (SELECT message_id FROM message_state INDEXED BY message_changes
      WHERE (state!='normal' OR current_version>1) AND state='unsent')
  OR m._id IN (SELECT message_id FROM message_ocr WHERE instr(lower(text),lower(:query)))
  OR instr('已收回的訊息',:query) AND m._id IN (SELECT message_id FROM message_state INDEXED BY message_changes
      WHERE (state!='normal' OR current_version>1) AND state='unsent'))"""


def connect():
    db = sqlite3.connect(DATABASE.as_uri() + "?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def condition(mode, query):
    return MODES[mode] + (f" AND {SEARCH}" if query else "")


def chats(payload=None):
    query, mode = (payload or {}).get("query", ""), (payload or {}).get("mode", "chats")
    config, db, result = load_config(), connect(), []
    counts = dict(db.execute(f"SELECT m._chatId,COUNT(*) FROM _message m WHERE {condition(mode, query)} GROUP BY m._chatId",
                             {"query": query}).fetchall()) if query or mode != "chats" else None
    for row in db.execute("""SELECT *,(SELECT MAX(_createdTime) FROM _message WHERE _chatId=chat_id) AS latestTime
            FROM archive_chats ORDER BY latestTime DESC"""):
        count = row["local_count"] if counts is None else counts.get(row["chat_id"], 0)
        if count or counts is None or query and query.lower() in row["name"].lower():
            last = db.execute(f"""SELECT _text AS text,_contentType AS kind,CASE WHEN _contentType=14 THEN {FILE_NAME} END AS fileName,
                (SELECT state FROM message_state WHERE message_id=m._id) AS state FROM _message m WHERE _chatId=?
                ORDER BY _createdTime DESC,_id DESC LIMIT 1""", (row["chat_id"],)).fetchone()
            result.append({**dict(row), "matchCount": count, "last": last and dict(last),
                           "tracking": chat_enabled(config, row["name"])})
    db.close()
    return result


def bootstrap(status):
    config, db = load_config(), connect()
    catalog = [dict(row) for row in db.execute("SELECT name,type FROM chat_catalog ORDER BY name")]
    db.close()
    return {"chats": chats(), "catalog": catalog, "status": status,
            "settings": {"names": config["chat_names"], "keywords": config["chat_name_keywords"],
                         "enabled": config["enabled"], "saveImages": config["save_images"],
                         "ocrEnabled": config.get("ocr_enabled", True), "fileExtensions": config.get("file_extensions", []),
                         "pollSeconds": config["poll_seconds"]}}


def file_types():
    """已保存聊天室中出現過的副檔名與則數，由多到少。"""
    db = connect()
    names = [row[0] or "" for row in db.execute(f"SELECT {FILE_NAME} FROM _message m WHERE _contentType=14")]
    db.close()
    return Counter(kind for name in names if (kind := Path(name).suffix[1:].lower()) and kind != "gif").most_common()


def file_path(message_id):
    db = connect()
    row = db.execute("SELECT relative_path FROM media_items WHERE message_id=? AND kind='file'", (message_id,)).fetchone()
    db.close()
    return row[0]


def messages(payload):
    """一頁訊息，由舊到新；offset 從最新一則往回算。"""
    query, mode, offset = payload.get("query", ""), payload.get("mode", "chats"), payload.get("offset", 0)
    limit = payload.get("limit", 160)
    db = connect()
    ceiling = payload.get("ceiling") or db.execute("SELECT COALESCE(MAX(rowid),0) FROM _message").fetchone()[0]
    clause = f"FROM _message m WHERE m._chatId=:chat AND m.rowid<=:ceiling AND {condition(mode, query)}"
    args = {"chat": payload["chat_id"], "ceiling": ceiling, "query": query, "limit": limit, "offset": offset}
    if query or mode != "chats":
        total = db.execute(f"SELECT COUNT(*) {clause}", args).fetchone()[0]
    else:
        total = db.execute("SELECT local_count FROM archive_chats WHERE chat_id=:chat", args).fetchone()[0]
    ids = json.dumps([row[0] for row in db.execute(
        f"SELECT m._id {clause} ORDER BY m._createdTime DESC,m._id DESC LIMIT :limit OFFSET :offset", args)])
    items = {row["id"]: {**dict(row), "reactions": json.loads(row["reactions"] or "[]"),
                         "isSelf": None if row["isSelf"] is None else bool(row["isSelf"]),
                         "video": {"path": row["mediaPath"], "state": row["mediaState"]} if row["mediaKind"] == "video" else None,
                         "hasFile": row["mediaKind"] == "file",
                         "emojis": [], "images": [], "versions": [], "events": []}
             for row in db.execute(f"""
        SELECT m._id AS id,m._text AS text,m.first_seen AS firstSeen,m._contentType AS kind,m._createdTime AS time,
          COALESCE(c._displayNameOverridden,c._displayName,s.sender_name) AS sender,s.is_self AS isSelf,s.state,
          s.current_version AS version,CASE WHEN m._contentType=14 THEN {FILE_NAME} END AS fileName,
          o.text AS ocrText,k.relative_path AS sticker,r.payload AS reactions,v.kind AS mediaKind,
          v.relative_path AS mediaPath,v.state AS mediaState
        FROM json_each(?) j JOIN _message m ON m._id=j.value JOIN message_state s ON s.message_id=m._id
        LEFT JOIN _contact c ON c._mid=m._from LEFT JOIN message_ocr o ON o.message_id=m._id
        LEFT JOIN stickers k ON k.message_id=m._id LEFT JOIN message_reactions r ON r.message_id=m._id
        LEFT JOIN media_items v ON v.message_id=m._id ORDER BY j.key DESC""", (ids,))}
    each = lambda sql: db.execute(sql.replace("$ids", "(SELECT value FROM json_each(?))"), (ids,))
    for row in each("""SELECT v.message_id,v.sha256,v.kind,v.relative_path,a.sha256 IS NOT NULL AS current
            FROM attachment_versions v LEFT JOIN attachments a ON a.message_id=v.message_id AND a.source_field=v.source_field
              AND a.sha256=v.sha256
            WHERE v.message_id IN $ids AND v.kind IN ('original_image','thumbnail_image') ORDER BY v.observed_at DESC"""):
        images = items[row["message_id"]]["images"]
        if all(image["hash"] != row["sha256"] for image in images):
            images.append({"path": "data/" + row["relative_path"].replace("\\", "/"), "role": row["kind"],
                           "hash": row["sha256"], "isCurrent": bool(row["current"])})
    emojis = {}
    for row in each("SELECT * FROM message_emojis WHERE message_id IN $ids ORDER BY start_utf16"):
        emojis.setdefault((row["message_id"], row["version"]), []).append(
            {"start": row["start_utf16"], "end": row["end_utf16"], "path": row["relative_path"], "alt": row["alt"]})
    for row in each("SELECT message_id,version,snapshot,observed_at FROM message_versions WHERE message_id IN $ids ORDER BY version"):
        content = json.loads(row["snapshot"])
        items[row["message_id"]]["versions"].append(
            {"version": row["version"], "text": content.get("text"), "kind": content.get("content_type"),
             "observedAt": row["observed_at"], "emojis": emojis.get((row["message_id"], row["version"]), [])})
    for row in each("SELECT message_id,event_type,observed_at FROM message_events WHERE message_id IN $ids ORDER BY event_id"):
        items[row["message_id"]]["events"].append({"type": row["event_type"], "time": row["observed_at"]})
    for item in items.values():
        item["emojis"] = emojis.get((item["id"], item["version"]), [])
        # 沒改過的訊息不另存版本，內容就是訊息本身。
        item["versions"] = item["versions"] or [{"version": 1, "text": item["text"], "kind": item["kind"],
                                                 "observedAt": item["firstSeen"], "emojis": item["emojis"]}]
    db.close()
    return {"messages": list(items.values()), "total": total, "offset": offset, "hasMore": offset + len(items) < total,
            "ceiling": ceiling}
