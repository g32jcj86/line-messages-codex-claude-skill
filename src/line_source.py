"""唯讀開啟電腦版 LINE 的本機資料庫，並整理聊天室與成員名稱。

資料庫的密碼是 32 個十六進位字元，只存在執行中的 LINE 記憶體裡。
找到後只留在本程式的記憶體：不寫檔、不印出、不上傳。
"""
from collections import Counter
import ctypes
import struct

import apsw
import pywintypes
import win32api
import win32process
import win32ts

from archive_assets import obj

QUERY_AND_READ = 0x0400 | 0x0010
PRIVATE_HEAP = 0x1000, 0x04, 0x20000  # 已配置、可讀寫、程序私有
LARGEST_BLOCK = 128 << 20
OFFICIAL_ACCOUNT = 16
# 每個位元組換成一個代號：h 是十六進位字元、z 是 0。這樣能用最快的子字串搜尋，不必逐位元組比對。
SHAPE = bytes(ord("h" if chr(b) in "0123456789abcdefABCDEF" else "." if b else "z") for b in range(256))


def heap_blocks(pid):
    process = win32api.OpenProcess(QUERY_AND_READ, False, pid)
    handle, info, address = ctypes.c_void_p(int(process)), ctypes.create_string_buffer(48), 0
    while ctypes.windll.kernel32.VirtualQueryEx(handle, ctypes.c_void_p(address), info, 48):
        base, _, _, _, size, *kind, _ = struct.unpack("QQIIQIIII", info)
        address = base + size
        if tuple(kind) == PRIVATE_HEAP and size <= LARGEST_BLOCK:
            try:
                yield win32process.ReadProcessMemory(process, base, size)
            except pywintypes.error:
                pass  # 查到之後、讀取之前，LINE 已經釋放這一塊。


def hex_strings(block):
    """剛好 32 個十六進位字元的字串；一般文字與 UTF-16 都找。"""
    shape = block.translate(SHAPE)
    for unit, encoding in (b"h", "ascii"), (b"hz", "utf-16le"):
        start = shape.find(unit * 32)
        while start >= 0:
            end = start + 32 * len(unit)
            exact = end
            while shape.startswith(unit, end):
                end += len(unit)
            if end == exact:
                yield block[start:end].decode(encoding).lower()
            start = shape.find(unit * 32, end)


def connect(path, key=""):
    db = apsw.Connection(str(path), flags=apsw.SQLITE_OPEN_READONLY)
    db.execute("PRAGMA cipher='aes128cbc'")
    db.execute(f"PRAGMA key='{key}'")
    db.row_trace = lambda cursor, row: dict(zip([column[0] for column in cursor.get_description()], row))
    return db


def find_key(path):
    seen = Counter(text for _, pid, name, _ in win32ts.WTSEnumerateProcesses() if name.lower() == "line.exe"
                   for block in heap_blocks(pid) for text in hex_strings(block))
    # 密碼通常會重複出現，從次數最多的開始試；同一條連線換密碼比重新開檔快約 20 倍。
    db = connect(path)
    for key, _ in seen.most_common():
        db.execute(f"PRAGMA key='{key}'")
        try:
            db.execute("SELECT 1 FROM sqlite_master").fetchone()
            return key
        except apsw.NotADBError:
            pass
    raise RuntimeError("LINE 沒有開著，或找不到資料庫密碼")


def contact_name(row):
    user = obj(row.get("_friendDetail")).get("user") or {}
    return (user.get("overriddenName") or row.get("_displayNameOverridden")
            or obj(row.get("_targetProfileDetail")).get("profileName")
            or row.get("_displayName") or row.get("_phoneDisplayName"))


def read_names(source):
    """傳回 [(聊天室, 名稱, 種類)]、{成員: 名稱}、自己的識別碼。"""
    rows = lambda sql: source.execute(sql).fetchall()
    contacts, me = rows("SELECT * FROM _contact"), rows("SELECT _mid,_displayName FROM _profile")[0]
    members = {r["_squareMemberMid"]: r["_displayName"] for r in rows("SELECT _squareMemberMid,_displayName FROM _squareMember")}
    members |= {r["_mid"]: contact_name(r) for r in contacts} | {me["_mid"]: me["_displayName"] or "我"}
    known = {r["_mid"]: (contact_name(r), "official" if r["_type"] == OFFICIAL_ACCOUNT else "personal") for r in contacts}
    known |= {r["_mid"]: ("多人聊天", "multi") for r in rows("SELECT _mid FROM _room")}
    known |= {r["_squareChatMid"]: (r["_name"], "open") for r in rows("SELECT _squareChatMid,_name FROM _squareChat")}
    known |= {r["_chatMid"]: (r["_chatName"], "group") for r in rows("SELECT _chatMid,_chatName FROM _groupChat")}
    known[me["_mid"]] = "Keep 筆記", "personal"
    chats = [r["_id"] for r in rows("SELECT _id FROM _chat ORDER BY _id")]
    return [(chat, known[chat][0] or chat, known[chat][1]) for chat in chats if chat in known], members, me["_mid"]
