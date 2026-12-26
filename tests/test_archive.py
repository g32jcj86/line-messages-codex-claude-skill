"""合成資料測試：runtime/python/python.exe -X utf8 -m unittest discover tests"""
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import archive_assets
import line_mcp_server as server
import line_source
import local_archive as archive
import viewer_queries as viewer

NOW = int(time.time() * 1000)
CONFIG = {"enabled": True, "chat_names": ["甲", "群"], "chat_name_keywords": [], "poll_seconds": 300, "save_images": True}
COLUMNS = ["_id", "_chatId", "_from", "_createdTime", "_text", "_contentType", "_contentMetadata", "_contentInfo", "_rev",
           "_type", "_status", "_eventInfo", "_reactions", "_reactionStatus"]


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "data").mkdir()
        (self.root / "logs").mkdir()
        self.line = self.root / "LINE"
        for module, name, value in [
                (archive, "ROOT", self.root), (archive, "DATABASE", self.root / "data/messages.sqlite"),
                (archive, "STATUS", self.root / "logs/status.json"), (viewer, "DATABASE", self.root / "data/messages.sqlite"),
                (viewer, "load_config", lambda: CONFIG), (archive_assets, "LINE", self.line),
                (archive_assets, "CACHE", self.line / "Cache")]:
            patch = mock.patch.object(module, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.source = sqlite3.connect(self.root / "source.db", isolation_level=None)
        self.addCleanup(self.source.close)
        self.source.row_factory = lambda cursor, row: dict(zip([c[0] for c in cursor.description], row))
        self.source.executescript(f"""CREATE TABLE _message (_id TEXT PRIMARY KEY,{','.join(COLUMNS[1:])});
            CREATE TABLE _chat (_id TEXT); INSERT INTO _chat VALUES ('a'),('g');
            CREATE TABLE _contact (_mid,_displayName,_displayNameOverridden,_type); INSERT INTO _contact VALUES ('a','甲',NULL,0);
            CREATE TABLE _groupChat (_chatMid,_chatName); INSERT INTO _groupChat VALUES ('g','群');
            CREATE TABLE _profile (_mid,_displayName); INSERT INTO _profile VALUES ('me','本人');
            CREATE TABLE _room (_mid);
            CREATE TABLE _squareChat (_squareChatMid,_name); CREATE TABLE _squareMember (_squareMemberMid,_displayName);""")
        self.db = archive.open_archive(self.root / "data/messages.sqlite")
        self.addCleanup(self.db.close)

    def put(self, identity, text="早安", age_days=0.0, chat="a", kind=0, sender="a", meta=None, info=None, rev=1, status=None):
        self.source.execute(f"INSERT OR REPLACE INTO _message VALUES ({','.join('?' * len(COLUMNS))})", (
            identity, chat, sender, int(NOW - age_days * archive.DAY), text, kind, meta and json.dumps(meta),
            info and json.dumps(info), rev, 1, 3, None, None, status and json.dumps(status)))

    def sync(self, full=False):
        if full:
            self.db.execute("UPDATE sync_marks SET full_at=0")
            self.db.commit()
        before = self.db.total_changes
        archive.sync_once(self.source, CONFIG, self.db)
        return self.db.total_changes - before

    def state(self, identity):
        return self.db.execute("SELECT state,current_version FROM message_state WHERE message_id=?", (identity,)).fetchone()

    def events(self, identity):
        return [r[0] for r in self.db.execute("SELECT event_type FROM message_events WHERE message_id=? ORDER BY event_id", (identity,))]

    def page(self, **payload):
        return viewer.messages({"chat_id": "a", **payload})

    def test_import_then_no_message_writes(self):
        self.put("1"), self.put("2", "舊", 90), self.put("3", "群組", chat="g", sender="me")
        self.sync()
        tables = ("_message", "message_state", "message_versions", "message_events", "message_reactions")
        dump = lambda: [self.db.execute(f"SELECT * FROM {t}").fetchall() for t in tables]
        before = dump()
        self.assertEqual(self.db.execute("SELECT chat_id,name,type,local_count FROM archive_chats ORDER BY 1").fetchall(),
                         [("a", "甲", "personal", 2), ("g", "群", "group", 1)])
        # 每個聊天室只更新核對時間（群組另有名稱一列）。
        self.assertLessEqual(self.sync(), 3)
        self.sync(full=True)
        self.assertEqual(dump(), before)
        self.assertEqual(self.db.execute("SELECT is_self,sender_name FROM message_state WHERE message_id='3'").fetchone(), (1, "本人"))

    def test_edit_unsend_missing_reappear_revision(self):
        for i in "12345":
            self.put(i)
        self.put("old", "很久以前", 30)
        self.sync()
        self.put("1", "改過了", rev=2), self.put("2", "早安", rev=9), self.put("3", None, meta={"UNSENT": True})
        self.source.execute("DELETE FROM _message WHERE _id IN ('4','old')")
        self.sync()
        self.assertEqual([self.state(i) for i in ("1", "2", "3", "4", "5", "old")], [
            ("edited", 2), ("revision_observed", 1), ("unsent", 2), ("source_missing", 1), ("normal", 1), ("normal", 1)])
        self.assertEqual(self.events("1"), ["content_changed"])
        self.assertEqual(self.events("2"), ["revision_changed"])
        self.assertEqual(self.events("3"), ["content_changed", "unsent_confirmed"])
        self.sync(full=True)
        self.assertEqual(self.state("old"), ("source_missing", 1))
        self.put("4"), self.put("old", "很久以前", 30)
        self.sync(full=True)
        self.assertEqual((self.state("4"), self.events("4")), (("normal", 1), ["source_missing", "source_reappeared"]))
        self.assertEqual(self.events("3"), ["content_changed", "unsent_confirmed"])
        versions = self.page()["messages"]
        first = next(m for m in versions if m["id"] == "1")
        self.assertEqual([v["text"] for v in first["versions"]], ["早安", "改過了"])

    def test_status_time_moves_when_nothing_changed(self):
        archive.write_status({"state": "running", "updated_at_ms": 1})
        self.assertGreaterEqual(json.loads(archive.STATUS.read_text(encoding="utf-8"))["updated_at_ms"], NOW)

    def test_backfilled_old_message_is_imported_without_full_scan(self):
        self.put("1"), self.sync()
        self.put("2", "補回來的舊訊息", 200), self.sync()
        self.assertEqual(self.state("2"), ("normal", 1))

    def test_image_arrives_late_and_is_not_an_edit(self):
        from PIL import Image
        meta = {"OID": "x", "FILE_SIZE": "10"}
        self.put("1", None, kind=1, meta=meta), self.sync()
        self.assertEqual(self.db.execute("SELECT state FROM media_sync").fetchone(), ("pending",))
        folder = self.line / "Cache/acc"
        folder.mkdir(parents=True)
        for name, color in (("t", "red"), ("o", "blue")):
            Image.new("RGB", (4, 4), color).save(folder / name, "PNG")
        self.put("1", None, kind=1, meta=meta, info={"thumbPath": str(folder / "t")}), self.sync()
        self.assertEqual(self.db.execute("SELECT state FROM media_sync").fetchone(), ("thumbnail_saved",))
        self.put("1", None, kind=1, meta=meta, info={"thumbPath": str(folder / "t"), "originalPath": str(folder / "o")})
        self.sync()
        images = self.page(mode="images")["messages"][0]["images"]
        self.assertEqual({i["role"] for i in images}, {"thumbnail_image", "original_image"})
        self.assertTrue(all((self.root / i["path"]).is_file() and i["isCurrent"] for i in images))
        self.assertEqual((self.state("1"), self.events("1")), (("normal", 1), []))

    def test_encrypted_original_is_found_by_size_and_key(self):
        import base64, hmac, io, os
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from PIL import Image
        buffer, key = io.BytesIO(), os.urandom(32)
        Image.new("RGB", (8, 8), "green").save(buffer, "PNG")
        data = buffer.getvalue()
        d = HKDF(algorithm=hashes.SHA256(), length=76, salt=None, info=b"FileEncryption").derive(key)
        body = Cipher(algorithms.AES(d[:32]), modes.CTR(d[64:] + bytes(4))).encryptor().update(data)
        folder = self.line / "Cache" / ("ab" * 20) / hashlib.sha1(b"a").hexdigest() / "m/x"
        folder.mkdir(parents=True)
        (folder / "blob").write_bytes(body + hmac.digest(d[32:64], body, "sha256"))
        (folder / "decoy").write_bytes(os.urandom(len(data) + 32))
        (self.line / "Cache/t").write_bytes(b"not an image")
        self.put("1", None, kind=1, meta={"FILE_SIZE": str(len(data))},
                 info={"thumbPath": str(self.line / "Cache/t"), "keyMaterial": base64.b64encode(key).decode()})
        self.sync()
        saved = self.page()["messages"][0]["images"][0]
        self.assertEqual((self.root / saved["path"]).read_bytes(), data)

    def encrypted(self, color, age_days=0):
        """一則只有縮圖資訊的圖片訊息，以及 LINE 點開後才會出現的加密原圖。"""
        import base64, hmac, io, os
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.kdf.hkdf import HKDF
        from PIL import Image
        buffer, key = io.BytesIO(), os.urandom(32)
        Image.new("RGB", (8, 8), color).save(buffer, "PNG")
        d = HKDF(algorithm=hashes.SHA256(), length=76, salt=None, info=b"FileEncryption").derive(key)
        body = Cipher(algorithms.AES(d[:32]), modes.CTR(d[64:] + bytes(4))).encryptor().update(buffer.getvalue())
        self.put(color, None, kind=1, age_days=age_days, meta={"FILE_SIZE": str(len(buffer.getvalue()))},
                 info={"keyMaterial": base64.b64encode(key).decode()})
        return body + hmac.digest(d[32:64], body, "sha256")

    def test_original_of_an_old_picture_opened_later_is_saved(self):
        folder = self.line / "Cache" / ("ab" * 20) / hashlib.sha1(b"a").hexdigest() / "m/x"
        folder.mkdir(parents=True)
        blob = self.encrypted("green", age_days=90)
        self.put("broken", None, kind=1, age_days=91)
        self.source.execute("UPDATE _message SET _contentMetadata='' WHERE _id='broken'")
        self.sync()
        self.assertEqual(self.page()["messages"][1]["images"], [])
        before = archive.cache_time(self.db)
        time.sleep(0.05)
        (folder / "blob").write_bytes(blob)
        archive_assets.chat_folders.cache_clear()
        self.assertGreater(archive.cache_time(self.db), before)
        self.sync()
        self.assertEqual(self.page()["messages"][1]["images"], [])
        archive.sync_once(self.source, CONFIG, self.db, NOW - 1000)
        self.assertEqual(self.page()["messages"][1]["images"][0]["role"], "original_image")

    def test_thumbnail_without_a_path_is_found_by_key(self):
        folder = self.line / "Cache" / ("ab" * 20) / hashlib.sha1(b"a").hexdigest() / "m/x"
        folder.mkdir(parents=True)
        (folder / "thumb").write_bytes(self.encrypted("green"))
        (folder / "other").write_bytes(self.encrypted("red"))
        self.source.execute("UPDATE _message SET _contentMetadata='{\"FILE_SIZE\": \"999999\"}'")
        self.source.execute("DELETE FROM _message WHERE _id='red'")
        self.sync()
        self.assertEqual([i["role"] for i in self.page()["messages"][0]["images"]], ["thumbnail_image"])

    def test_picture_downloaded_outside_the_cache_is_saved(self):
        from PIL import Image
        saved = self.root / "Downloads.png"
        Image.new("RGB", (6, 6), "blue").save(saved)
        for identity, size in ("same", saved.stat().st_size), ("replaced", 5):
            self.put(identity, None, kind=1, meta={"FILE_SIZE": str(size)}, info={"downloadedPath": str(saved)})
        self.sync()
        self.assertEqual({m["id"]: [i["role"] for i in m["images"]] for m in self.page()["messages"]},
                         {"same": ["original_image"], "replaced": []})

    def test_sent_file_is_kept_after_line_deletes_it(self):
        from PIL import Image
        sent = self.line / "Cache/acc/tmp/shot.jpg"
        sent.parent.mkdir(parents=True)
        Image.new("RGB", (6, 6), "blue").save(sent, "JPEG")
        data = sent.read_bytes()
        archive_assets.keep_sent_files(self.root)
        sent.unlink()
        self.put("1", None, kind=1, sender="me", info={"originalPath": str(sent)})
        self.sync()
        image = self.page()["messages"][0]["images"][0]
        self.assertEqual((image["role"], (self.root / image["path"]).read_bytes()), ("original_image", data))

    def test_files_are_saved_by_extension(self):
        for name in ("報價.PDF", "a.zip", "換過.pdf"):
            (self.root / name).write_bytes(b"x" * 9)
        self.put("0"), self.sync()
        for identity, name, size in ("1", "報價.PDF", 9), ("2", "a.zip", 9), ("3", "換過.pdf", 5):
            self.put(identity, None, kind=14, age_days=30, meta={"FILE_SIZE": str(size)}, info={"fileName": name})
        self.sync()
        self.assertEqual([m["fileName"] for m in self.page()["messages"][:3]], ["報價.PDF", "a.zip", "換過.pdf"])
        for identity, name, size in ("1", "報價.PDF", 9), ("2", "a.zip", 9), ("3", "換過.pdf", 5):
            self.put(identity, None, kind=14, age_days=30, meta={"FILE_SIZE": str(size)},
                     info={"fileName": name, "downloadedPath": str(self.root / name)})
        with mock.patch.dict(CONFIG, {"file_extensions": ["pdf"]}):
            self.sync()
        self.assertEqual([m["id"] for m in self.page()["messages"] if m["hasFile"]], ["1"])
        saved = self.root / viewer.file_path("1")
        self.assertEqual((saved.name.split("_")[1], saved.read_bytes()), ("報價.PDF", b"x" * 9))
        self.assertEqual(dict(viewer.file_types()), {"pdf": 2, "zip": 1})

    def test_settings_accept_only_plain_extensions(self):
        import desktop_viewer
        (self.root / "config").mkdir()
        target = self.root / "config/archive-settings.json"
        target.write_text("{}")
        payload = {**CONFIG, "poll_seconds": 10, "ocr_enabled": True, "file_extensions": ["pdf", "7z"]}
        bridge = desktop_viewer.SettingsBridge(self.root, sync=lambda wait: {})
        bridge.save_settings(payload)
        self.assertEqual(json.loads(target.read_text("utf-8"))["file_extensions"], ["pdf", "7z"])
        with self.assertRaises(ValueError):
            bridge.save_settings({**payload, "file_extensions": ["../x"]})

    def test_sticker_emoji_and_reactions(self):
        from PIL import Image
        package = "a" * 24
        for path in ("Data/Sticker/12/34.png", f"Data/Sticon/{package}/001.png"):
            (self.line / path).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (4, 4)).save(self.line / path)
        self.put("1", None, kind=7, meta={"STKPKGID": "12", "STKID": "34", "STKVER": "1"})
        resource = {"S": 1, "E": 3, "productId": package, "sticonId": "001"}
        self.put("2", "嗨(a", meta={"REPLACE": json.dumps({"sticon": {"resources": [resource]}})},
                 status={"reactionList": [{"reactionType": {"predefinedReactionType": 2}}] * 2})
        self.sync()
        items = {m["id"]: m for m in self.page()["messages"]}
        self.assertTrue((self.root / items["1"]["sticker"]).is_file())
        self.assertEqual([(e["start"], e["end"], e["alt"]) for e in items["2"]["emojis"]], [(1, 3, "(a")])
        self.assertEqual(items["2"]["reactions"], [{"text": "👍", "path": None, "count": 2}])
        self.source.execute("UPDATE _message SET _reactionStatus=NULL")
        self.sync()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM message_reactions").fetchone(), (0,))

    def test_migration_keeps_messages_and_makes_no_events(self):
        self.put("1"), self.put("2", None, kind=1, meta={"OID": "x"}), self.sync()
        tables = ("_message", "message_state", "message_versions", "message_events")
        dump = lambda db: [db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in tables]
        before = dump(self.db)
        self.db.executescript("""ALTER TABLE message_versions ADD COLUMN content_hash TEXT; ALTER TABLE message_state ADD COLUMN current_hash TEXT;
            INSERT INTO message_versions VALUES ('1',1,'{}',5,'h'); DROP TABLE sync_marks; DROP INDEX message_scan; DROP INDEX message_changes; PRAGMA user_version=0;
            CREATE INDEX archive_chat_time ON _message(_chatId,_createdTime,_id); CREATE TABLE sync_checkpoints (x);
            INSERT INTO message_reactions VALUES ('1','[]',1),('2','[{"text":"x"}]',1);""")
        self.db.close()
        for _ in range(2):
            self.db = archive.open_archive(self.root / "data/messages.sqlite")
            self.addCleanup(self.db.close)
        self.assertEqual(dump(self.db), before)
        self.assertEqual(self.db.execute("SELECT message_id FROM message_reactions").fetchall(), [("2",)])
        self.sync()
        self.assertEqual(dump(self.db), before)

    def test_pages_modes_and_search(self):
        for i in range(400):
            self.put(f"{i:03}", f"第 {i} 則 Hello", (400 - i) / 10)
        self.put("file", None, kind=14, meta={"FILE_NAME": "報價單.PDF"}, age_days=60)
        self.put("pic", None, kind=1, age_days=61), self.put("gone", "祕密", age_days=0.5)
        self.sync()
        self.put("gone", None, age_days=0.5, meta={"UNSENT": True}), self.sync()
        self.db.execute("INSERT INTO message_ocr VALUES ('pic','發票 Total 300')")
        self.db.commit()
        page = self.page()
        self.assertEqual((page["total"], len(page["messages"]), page["hasMore"], page["messages"][-1]["id"]), (403, 160, True, "399"))
        seen = [m["id"] for offset in (320, 160, 0) for m in self.page(offset=offset, ceiling=page["ceiling"])["messages"]]
        self.assertEqual((len(seen), len(set(seen))), (403, 403))
        self.assertEqual(seen, [r[0] for r in self.db.execute("SELECT _id FROM _message ORDER BY _createdTime,_id")])
        find = lambda query, **kw: [m["id"] for m in self.page(query=query, **kw)["messages"]]
        self.assertEqual(find("第 12 則"), ["012"])
        self.assertEqual(self.page(query="hello")["total"], 400)
        self.assertEqual((find("報價單.pdf"), find("total 300"), find("[圖片]")), (["file"], ["pic"], ["pic"]))
        self.assertEqual((find("已收回"), find("100%"), find("'")), (["gone"], [], []))
        self.assertEqual([m["id"] for m in self.page(mode="changes")["messages"]], ["gone"])
        self.assertEqual([(c["name"], c["matchCount"]) for c in viewer.chats({"query": "hello"})], [("甲", 400)])
        self.assertEqual([c["name"] for c in viewer.chats()], ["甲", "群"])

    def test_key_search_matches_plain_regex(self):
        import random
        rng = random.Random(1)
        hexes = lambda n: "".join(rng.choices("0123456789abcdefABCDEF", k=n)).encode()
        parts = []
        for _ in range(3000):
            n = rng.choice((8, 31, 32, 32, 33, 64))
            value = hexes(n)
            parts += [rng.choice((b"", b"\0", b"g", b" ", b"\0\0")), rng.choice((value, value.decode().encode("utf-16le")))]
        chunk = b"".join(parts)
        digit = b"[0-9a-fA-F]"
        plain = re.findall(b"(?<!%b)%b{32}(?!%b)" % (digit, digit, digit), chunk)
        wide = re.findall(b"(?<!%b\0)(?:%b\0){32}(?!%b\0)" % (digit, digit, digit), chunk)
        self.assertGreater(min(len(plain), len(wide)), 100)
        self.assertEqual(sorted(line_source.hex_strings(chunk)),
                         sorted([m.decode().lower() for m in plain] + [m.decode("utf-16le").lower() for m in wide]))

    def test_key_opens_only_the_right_database(self):
        import apsw
        path, key = self.root / "encrypted.edb", "0123456789abcdef" * 2
        db = apsw.Connection(str(path))
        for sql in ("PRAGMA cipher='aes128cbc'", f"PRAGMA key='{key}'", "CREATE TABLE t (a)", "INSERT INTO t VALUES (7)"):
            db.execute(sql)
        db.close()
        heap = b"x" + b"f" * 32 + b"\0\0" + key.encode("utf-16le") + b"\0\0"
        processes = mock.patch.object(line_source.win32ts, "WTSEnumerateProcesses", lambda: [(1, 5, "LINE.exe", None)])
        with processes, mock.patch.object(line_source, "heap_blocks", lambda pid: [heap]):
            self.assertEqual(line_source.find_key(path), key)
        with processes, mock.patch.object(line_source, "heap_blocks", lambda pid: [heap[:40]]):
            self.assertRaises(RuntimeError, line_source.find_key, path)
        db = line_source.connect(path, key)
        self.assertEqual(db.execute("SELECT * FROM t").fetchall(), [{"a": 7}])
        self.assertRaises(apsw.ReadOnlyError, db.execute, "DELETE FROM t")
        db.close()

    def test_names_and_chat_types(self):
        self.source.executescript("""DELETE FROM _chat; INSERT INTO _chat VALUES ('a'),('bot'),('g'),('me'),('o'),('r'),('stranger');
            INSERT INTO _contact VALUES ('bot','商店','我取的名字',16); INSERT INTO _room VALUES ('r');
            INSERT INTO _squareChat VALUES ('o','社群'); INSERT INTO _squareMember VALUES ('m1','成員'),('a','別名');""")
        chats, members, me = line_source.read_names(self.source)
        self.assertEqual(chats, [("a", "甲", "personal"), ("bot", "我取的名字", "official"), ("g", "群", "group"),
                                 ("me", "Keep 筆記", "personal"), ("o", "社群", "open"), ("r", "多人聊天", "multi")])
        self.assertEqual((members, me), ({"a": "甲", "bot": "我取的名字", "m1": "成員", "me": "本人"}, "me"))
        detail = {"_friendDetail": '{"user":{"overriddenName":"備註"}}', "_targetProfileDetail": '{"profileName":"新名稱"}'}
        self.assertEqual(line_source.contact_name(detail | {"_displayName": "舊"}), "備註")
        self.assertEqual(line_source.contact_name(detail | {"_friendDetail": None, "_displayName": "舊"}), "新名稱")

    def ask(self, tool, **arguments):
        access = {"enabled": True, "max_messages_per_call": 100, "max_response_bytes": 262144, "max_session_messages": 5000,
                  "max_session_bytes": 2097152, "allowed_since": None, "allowed_until": None, **arguments.pop("access", {})}
        (self.root / "access.json").write_text(json.dumps(access), encoding="utf-8")
        with mock.patch.object(server, "ACCESS", self.root / "access.json"), \
                mock.patch.object(server, "used", self.used), \
                mock.patch.object(server, "request_sync", lambda: {"state": "synced"}), \
                mock.patch.object(archive, "load_config", lambda: CONFIG):
            return getattr(server, tool)(**arguments)

    def test_ai_reads_every_message_once_and_respects_limits(self):
        self.used = {"messages": 0, "bytes": 0}
        for i in range(30):
            self.put(f"{i:02}", f"第 {i} 則 ABC", (30 - i // 2) / 10)  # 每兩則時間相同
        self.put("pic", None, kind=1, age_days=9), self.put("file", None, kind=14, meta={"FILE_NAME": "報價.pdf"}, age_days=8)
        self.put("g", "群組秘密 abc", chat="g"), self.sync()
        self.db.execute("INSERT INTO message_ocr VALUES ('pic','發票 abc')")
        self.db.commit()
        span = {"since": "2020-01-01T00:00:00+08:00", "until": "2099-01-01T00:00:00Z"}
        seen, cursor = [], None
        while True:
            page = self.ask("line_read_archive", chat_name="甲", limit=7, cursor=cursor, **span)
            seen += [m["message_id"] for m in page["items"]]
            cursor = page["next_cursor"]
            if not page["has_more"]:
                break
        self.assertEqual(seen, ["pic", "file"] + [f"{i:02}" for i in range(30)])
        self.assertIsNone(cursor)
        self.assertEqual(self.used["messages"], 32)
        find = lambda *words, **kw: self.ask("line_search_archive", chat_name="甲", keywords=list(words), **kw)["items"]
        self.assertEqual(len(find("abc")), 31)
        self.assertEqual((find("發票")[0]["match_sources"], find("第 3 則")[0]["match_sources"]), (["image_ocr"], ["message_text"]))
        self.assertEqual([m["message_id"] for m in find("第 3 則", "ABC", match_mode="all")], ["03"])
        self.assertEqual((find("100%"), find("'"), find("群組秘密")), ([], [], []))
        self.assertEqual(self.ask("line_read_archive", chat_name="甲", **span)["items"][1]["filename"], "報價.pdf")
        self.put("05", "改過", (30 - 2) / 10, rev=2), self.sync()
        self.assertEqual([(m["message_id"], m["version_count"]) for m in find("改過", content_scope="changes")], [("05", 2)])
        # 沒選的聊天室、關閉、超出日期與用完額度都讀不到。
        with self.assertRaises(PermissionError):
            self.ask("line_read_archive", chat_name="別人", **span)
        with self.assertRaises(PermissionError):
            self.ask("line_read_archive", chat_name="甲", access={"enabled": False}, **span)
        self.assertEqual(self.ask("line_read_archive", chat_name="甲", access={"allowed_until": "2020-06-01T00:00:00+08:00"}, **span)["items"], [])
        self.assertEqual(len(self.ask("line_read_archive", chat_name="甲", limit=999, access={"max_messages_per_call": 5}, **span)["items"]), 5)
        small = self.ask("line_read_archive", chat_name="甲", access={"max_response_bytes": 4096}, **span)
        self.assertTrue(small["has_more"] and 0 < len(small["items"]) < 32 and len(json.dumps(small)) <= 4096)
        with self.assertRaises(PermissionError):
            self.ask("line_read_archive", chat_name="甲", access={"max_session_messages": 5}, **span)
        with self.assertRaises(ValueError):
            self.ask("line_read_archive", chat_name="甲", since="2020-01-01T00:00:00", until="2021-01-01T00:00:00")


if __name__ == "__main__":
    unittest.main()
