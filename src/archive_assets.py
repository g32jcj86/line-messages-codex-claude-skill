"""保存已封存訊息引用的本機圖片、影片、貼圖與表情；不連網、不重新壓縮。

decrypt 改寫自 bensonmaxai/line-desktop-mcp (MIT)，見 LINE_MEDIA_LICENSE.txt。
"""
import base64
from functools import lru_cache
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from PIL import Image

LINE = Path(os.environ["LOCALAPPDATA"]) / "LINE"
CACHE = (LINE / "Cache").resolve()
MAX_BYTES = 128 * 1024 * 1024
EXTENSIONS = {"PNG": ".png", "JPEG": ".jpg", "GIF": ".gif", "WEBP": ".webp"}
PREDEFINED = {2: "👍", 3: "❤️", 4: "😆", 5: "😮", 6: "😢", 7: "😡"}


def obj(value):
    """LINE 的 JSON 欄位；空值或格式不符時視為空物件。"""
    try:
        result = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def image_ext(data):
    try:
        with Image.open(io.BytesIO(data)) as image:
            if image.width * image.height > 40_000_000:
                return None
            image.load()
            return EXTENSIONS.get(image.format)
    except Exception:  # 解碼不可信的位元組，任何失敗都只代表「不是可用圖片」。
        return None


def save_file(root, folder, data, extension):
    digest = hashlib.sha256(data).hexdigest()
    relative = f"data/{folder}/{digest}{extension}"
    target = Path(root) / relative
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_bytes(data)
        os.replace(temp, target)
    return relative, digest


def first_image(root, folder, base, names):
    """依序找第一個存在且可解碼的圖檔，存入封存後傳回相對路徑。"""
    for name in names:
        path = base / name
        if path.is_file():
            data = path.read_bytes()
            extension = image_ext(data)
            if extension:
                return save_file(root, folder, data, extension)[0]


@lru_cache(maxsize=None)
def sticker(root, package, identity, version):
    names = [f"{identity}.png", f"{identity}.webp", f"animation/{identity}.png"]
    return first_image(root, "stickers", LINE / "Data/Sticker" / package, [f"{version}/{n}" for n in names if version] + names)


@lru_cache(maxsize=None)
def emoji(root, package, identity, version, animated):
    names = [f"{identity}.png", f"{identity}.webp", f"animation/{identity}_animation.png", f"animation/{identity}.png"]
    names = names[2:] + names[:2] if animated else names
    return first_image(root, "emojis", LINE / "Data/Sticon" / package, [f"{version}/{n}" for n in names if version] + names)


def emoji_path(root, item):
    package, identity = str(item.get("productId")), str(item.get("sticonId", item.get("emojiId")))
    version = str(item.get("version", ""))
    if re.fullmatch("[a-f0-9]{24}", package) and re.fullmatch("[0-9]{1,6}", identity):
        return emoji(root, package, identity, version if re.fullmatch("[0-9]{1,8}", version) else "",
                     item.get("resourceType") in ("ANIMATION", 2))


def inline_emojis(text, metadata):
    """訊息文字中的表情貼；位置以 UTF-16 計算。"""
    items = obj(obj(obj(metadata).get("REPLACE")).get("sticon")).get("resources") or []
    encoded, last = (text or "").encode("utf-16-le", "surrogatepass"), 0
    for item in sorted((i for i in items if type(i.get("S")) is int and type(i.get("E")) is int), key=lambda i: i["S"]):
        if last <= item["S"] < item["E"] <= len(encoded) // 2:
            last = item["E"]
            yield item, encoded[item["S"] * 2:last * 2].decode("utf-16-le", "replace")


def reactions(raw, status, root):
    """整理成 [{text,path,count}] 的 JSON；沒有回應時傳回 None。"""
    if not re.search("eactionType|PaidType|PredefinedType", (raw or "") + (status or "")):
        return None
    records = obj(status).get("reactionList")
    groups = {}
    for record in records if isinstance(records, list) else obj(raw).values():
        record = obj(record)
        kind = obj(record.get("reactionType"))
        paid = obj(record.get("PaidType", kind.get("paidReactionType")))
        code = record.get("PredefinedType", kind.get("predefinedReactionType"))
        if paid:
            key, value = (paid.get("productId"), paid.get("emojiId")), {"text": "表情貼", "path": emoji_path(root, paid)}
        elif type(code) is int and code > 0:
            key, value = code, {"text": PREDEFINED.get(code, "表情回應"), "path": None}
        else:
            continue
        groups.setdefault(key, {**value, "count": 0})["count"] += 1
    return json.dumps(list(groups.values()), ensure_ascii=False) if groups else None


def cipher(material):
    """傳回（驗證金鑰, 串流加解密器）。"""
    derived = HKDF(algorithm=hashes.SHA256(), length=76, salt=None, info=b"FileEncryption").derive(base64.b64decode(material))
    return derived[32:64], Cipher(algorithms.AES(derived[:32]), modes.CTR(derived[64:] + bytes(4))).decryptor()


def decrypt(data, material):
    key, stream = cipher(material)
    if hmac.compare_digest(hmac.digest(key, data[:-32], "sha256"), data[-32:]):
        return stream.update(data[:-32])


def keep_sent_files(root):
    """LINE 傳圖時把原圖放在 tmp，傳完就刪；先複製到 data/outbox，等訊息出現再認領。"""
    for path in CACHE.glob("*/tmp/*"):
        target = Path(root) / "data/outbox" / path.name
        try:
            if not target.exists() or target.stat().st_size != path.stat().st_size:
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(path, target)
        except OSError:  # LINE 還在寫入或剛好刪除，下一秒再試。
            continue


def cache_path(root, value):
    """只接受 LINE 快取資料夾內的實際檔案；已被 LINE 刪掉的傳圖暫存檔改用保留的複本。"""
    if value:
        path = Path(value).resolve()
        if path.is_relative_to(CACHE):
            path = path if path.is_file() else Path(root) / "data/outbox" / path.name
            if path.is_file() and path.stat().st_size <= MAX_BYTES:
                return path


@lru_cache(maxsize=None)
def chat_folders(chat_id, kind):
    """聊天室在 LINE 快取中的媒體資料夾（每個登入帳號各一）；kind 為 m（圖片）或 v（影片）。"""
    name = f"{hashlib.sha1(chat_id.encode()).hexdigest()}/{kind}"
    return [folder / name for folder in CACHE.glob("[0-9a-f]" * 40) if (folder / name).is_dir()]


def cache_time(db):
    """圖片快取最後一次有新檔案的時間（毫秒）。"""
    # os.stat 才是即時的；Windows 列目錄附帶的資料夾時間會延遲更新。
    return max((os.stat(entry.path).st_mtime * 1000 for chat, in db.execute("SELECT chat_id FROM sync_marks")
                for folder in chat_folders(chat, "m") for entry in os.scandir(folder)), default=0)


@lru_cache(maxsize=None)
def by_size(directory):
    """快取資料夾的「檔案大小 → (修改時間, 路徑)」索引；每輪同步只掃一次。"""
    sizes = {}
    for folder in os.scandir(directory):
        for entry in os.scandir(folder) if folder.is_dir() else ():
            stat = entry.stat()
            sizes.setdefault(stat.st_size, []).append((stat.st_mtime * 1000, entry.path))
    return sizes


@lru_cache(maxsize=None)
def head(path, modified):
    with open(path, "rb") as file:
        return file.read(3)


@lru_cache(maxsize=None)
def by_head(directory):
    """快取資料夾的「前 3 個位元組 → 路徑」索引；檔案沒變就不重讀。"""
    heads = {}
    for modified, path in (file for files in by_size(directory).values() for file in files):
        heads.setdefault(head(path, modified), []).append(path)
    return heads


def media_bytes(root, row, fields, folders, after=0):
    """依序產生 (欄位, 內容)：先是訊息指名的檔案，再以大小找候選、用訊息金鑰驗證。

    只讀 after（毫秒）之後出現的檔案；舊檔上次已經試過，結果不會變。"""
    info = obj(row["_contentInfo"])
    key = info.get("keyMaterial")
    for field in fields:
        path = cache_path(root, info.get(field))
        if path and path.stat().st_mtime * 1000 >= after:
            data = path.read_bytes()
            yield field, data
            if key:
                yield field, decrypt(data, key)
    size = int(obj(row["_contentMetadata"]).get("FILE_SIZE") or 0)
    # 在 LINE 按「下載」另存的原圖在快取之外；大小要和訊息記載的完全相同才採用。
    saved = Path(info.get("downloadedPath") or "")
    if "originalPath" in fields and 0 < size < MAX_BYTES and saved.is_file() and saved.stat().st_size == size:
        yield "downloadedPath", saved.read_bytes()
    if key and 0 < size < MAX_BYTES:
        for kind in folders:
            for folder in chat_folders(row["_chatId"], kind):
                for modified, path in by_size(folder).get(size + 32, ()):
                    if modified >= after:
                        yield "authenticatedOriginal", decrypt(Path(path).read_bytes(), key)
    if key and "thumbPath" in fields and not info.get("thumbPath"):
        # LINE 有時不記縮圖位置：用訊息金鑰算出加密後的圖片檔頭，直接查出是哪個檔案。
        for magic in (b"\xff\xd8\xff", b"\x89PN", b"GIF", b"RIF"):
            wanted = cipher(key)[1].update(magic)
            for folder in chat_folders(row["_chatId"], "m"):
                for path in by_head(folder).get(wanted, ()):
                    yield "thumbPath", decrypt(Path(path).read_bytes(), key)


def attach(db, identity, field, saved, kind, now):
    path, digest = saved[0].removeprefix("data/"), saved[1]
    db.execute("""INSERT INTO attachments VALUES (?,?,?,?,?,'saved') ON CONFLICT DO UPDATE SET
        relative_path=excluded.relative_path,sha256=excluded.sha256,kind=excluded.kind WHERE sha256!=excluded.sha256""",
        (identity, field, path, digest, kind))
    db.execute("INSERT OR IGNORE INTO attachment_versions VALUES (?,?,?,?,?,?)", (identity, field, digest, path, kind, now))


def save_image(db, root, row, now):
    before = row["media"]
    state, found, opaque = before or "pending", [], []
    # 已有縮圖時只再找原圖。
    fields = ("originalPath", "filePath", "path") if before == "thumbnail_saved" else ("thumbPath", "originalPath", "filePath", "path")
    for field, data in media_bytes(root, row, fields, "m", row["attempted_at"] or 0):
        extension = data and image_ext(data)
        if extension:
            state, kind = ("thumbnail_saved", "thumbnail_image") if field == "thumbPath" else ("original_saved", "original_image")
            found.append((field, save_file(root, "images", data, extension), kind))
            if state == "original_saved":
                break
        elif data:
            opaque.append((field, data))
    if state == "pending":
        # 解不開的快取檔原樣備存，不宣稱是圖片。
        found = [(field, save_file(root, "images", data, ".eimg"), "encrypted_or_unknown_cache") for field, data in opaque]
    if state != before or found or opaque:
        with db:
            for item in found:
                attach(db, row["_id"], *item, now)
            db.execute("INSERT OR REPLACE INTO media_sync VALUES (?,?,?)", (row["_id"], state, now))


def video_seconds(data):
    """在隔離的子程序解碼；不是可用影片時傳回 None。"""
    if data[4:8] != b"ftyp" and not data.startswith(b"\x1a\x45\xdf\xa3"):
        return None
    try:
        result = subprocess.run([sys.executable, "-X", "utf8", Path(__file__).with_name("video_probe.py")], input=data,
                                capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return None
    return json.loads(result.stdout)["duration"] if result.returncode == 0 else None


def save_clip(db, root, row, now):
    """保存原始 GIF 與 15 秒內的影片。"""
    gif = row["_contentType"] == 14
    if gif and not str(obj(row["_contentMetadata"]).get("FILE_NAME") or row["_text"] or "").lower().endswith(".gif"):
        return
    state, saved, seconds = "pending", None, None
    for _, data in media_bytes(root, row, ("videoPath", "originalPath", "filePath", "path"), "mv"):
        if gif and data and image_ext(data) == ".gif":
            state, saved = "saved", save_file(root, "images", data, ".gif")
        elif not gif and data and (seconds := video_seconds(data)):
            state = "too_long" if seconds > 15 else "saved"
            if state == "saved":
                saved = save_file(root, "videos", data, ".mp4" if data[4:8] == b"ftyp" else ".webm")
        if state != "pending":
            break
    if state != row["media"]:
        with db:
            if gif and saved:
                attach(db, row["_id"], "gifOriginal", saved, "original_image", now)
            db.execute("INSERT OR REPLACE INTO media_items VALUES (?,?,?,?,?)",
                       (row["_id"], "gif" if gif else "video", saved and saved[0], seconds, state))


def save_files(db, root, extensions):
    """複製 LINE 已下載或從這台電腦傳出的檔案；大小要和訊息記載的相同，只收選定的副檔名。"""
    for identity, metadata, info, text in db.execute("""SELECT _id,_contentMetadata,_contentInfo,_text FROM _message
            WHERE _contentType=14 AND _chatId IN (SELECT chat_id FROM sync_marks)
              AND _id NOT IN (SELECT message_id FROM media_items)""").fetchall():
        meta, info = obj(metadata), obj(info)
        name, size = str(meta.get("FILE_NAME") or info.get("fileName") or text or ""), int(meta.get("FILE_SIZE") or 0)
        if Path(name).suffix[1:].lower() not in extensions:
            continue
        for path in (Path(info[key]) for key in ("downloadedPath", "originalPath", "path") if info.get(key)):
            try:
                if not size or not path.is_file() or path.stat().st_size != size:
                    continue
                with open(path, "rb") as file:
                    digest = hashlib.file_digest(file, "sha256").hexdigest()
                clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)[-100:].rstrip(". ")
                relative = f"data/files/{digest[:12]}_{clean}"
                target = Path(root) / relative
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(path, target.with_name(digest + ".tmp"))
                os.replace(target.with_name(digest + ".tmp"), target)
            except OSError:  # 檔案正被其他程式鎖住，下次同步再試。
                continue
            with db:
                db.execute("INSERT INTO media_items VALUES (?,'file',?,NULL,'saved')", (identity, relative))
            break


def save_assets(db, root, since, now, images, opened_after=None, extensions=()):
    """補齊 since 之後、還沒保存的媒體；opened_after 之後才在 LINE 點開的舊圖也一併補上原圖。"""
    for cached in (sticker, emoji, by_size, by_head, chat_folders):
        cached.cache_clear()
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row

    def rows(kinds, extra="", join="", sizes="[]"):
        return cursor.execute(f"""SELECT m.*{extra} FROM _message m {join} AND m._contentType IN ({kinds})
            AND (m._createdTime>=? OR CASE WHEN json_valid(m._contentMetadata)
                THEN m._contentMetadata->>'FILE_SIZE' END IN (SELECT value FROM json_each(?)))
            AND m._chatId IN (SELECT chat_id FROM sync_marks)""", (since, sizes)).fetchall()

    found = []
    for row in rows(7, join="LEFT JOIN stickers s ON s.message_id=m._id WHERE s.message_id IS NULL"):
        meta = obj(row["_contentMetadata"])
        package, identity, version = (str(meta.get(key) or "") for key in ("STKPKGID", "STKID", "STKVER"))
        if re.fullmatch("[0-9]+/[0-9]+/[0-9]*", f"{package}/{identity}/{version}"):
            found.append((row["_id"], sticker(root, package, identity, version)))
    marks = [(row["_id"], row["version"], item["S"], item["E"], emoji_path(root, item), text)
             for row in rows(0, ",s.current_version AS version", """JOIN message_state s ON s.message_id=m._id
                 WHERE m._contentMetadata LIKE '%sticon%'""") for item, text in inline_emojis(row["_text"], row["_contentMetadata"])]
    with db:
        db.executemany("INSERT INTO stickers VALUES (?,?)", [item for item in found if item[1]])
        db.executemany("INSERT OR IGNORE INTO message_emojis VALUES (?,?,?,?,?,?)", [item for item in marks if item[4]])
    if images:
        opened = [str(size - 32) for chat, in db.execute("SELECT chat_id FROM sync_marks") for folder in chat_folders(chat, "m")
                  for size, files in by_size(folder).items() if max(files)[0] >= opened_after] if opened_after else []
        for row in rows(1, ",j.state AS media,j.attempted_at", """LEFT JOIN media_sync j ON j.message_id=m._id
                WHERE COALESCE(j.state,'')!='original_saved'""", json.dumps(opened)):
            save_image(db, root, row, now)
    for row in rows("2,14", ",i.state AS media", """LEFT JOIN media_items i ON i.message_id=m._id
            WHERE COALESCE(i.state,'pending')='pending'"""):
        save_clip(db, root, row, now)
    save_files(db, root, set(extensions) - {"gif"})  # GIF 已當成圖片保存。
