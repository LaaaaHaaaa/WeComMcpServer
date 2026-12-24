#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""企业微信本地服务引擎：流式解密源库 -> 本地 SQLite 缓存库（首次全量 + 后续增量）。

内存控制：
  - 解密按 4KB 页流式读写磁盘，绝不在内存里拼整库
  - 源消息按 LID 增量游标过滤，分批（每批 500 行）写入缓存 SQLite 与 FTS5 索引
  - MCP 查询全部走 SQLite SQL 索引 LIMIT/OFFSET，只读缓存库，不碰源库
"""
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import struct
import time

from Crypto.Cipher import AES

SALT_S = b'sAlT'
PAGE_SZ = 4096
MD5 = lambda x: hashlib.md5(x).digest()
ANSI_RE = re.compile(r'\x1b\[[0-9;]*m|[\x00-\x08\x0b-\x1f\x7f]')


def page_iv(n: int) -> bytes:
    z = n + 1
    seq = bytearray()
    for _ in range(4):
        q = z // 52774
        z = 40692 * (z - 52774 * q) - 3791 * q
        if z < 0:
            z += 2147483399
        seq += struct.pack('<I', z & 0xFFFFFFFF)
    return MD5(bytes(seq))


class PageCipher:
    def __init__(self, raw_key: bytes):
        if len(raw_key) != 16:
            raise ValueError('Key 必须为 16 字节（32 位十六进制）')
        self.raw_key = raw_key
        # 缓存派生页密钥的摘要辅助，按页算不影响速度
        self._md5_prefix = raw_key

    def decrypt_page(self, data: bytes, n: int) -> bytes:
        pk = MD5(self._md5_prefix + struct.pack('<I', n) + SALT_S)
        iv = page_iv(n)
        body = (data[8:16] + data[24:4096]) if n == 1 else data[:4096]
        if len(body) < 4096 - (16 if n == 1 else 0):
            body = body + b'\x00' * ((4096 - (16 if n == 1 else 0)) - len(body))
        plain = AES.new(pk, AES.MODE_CBC, iv).decrypt(body)
        return (b'SQLite format 3\0' + plain) if n == 1 else plain


def verify_key_against_db(cipher: PageCipher, db_path: str) -> bool:
    try:
        with open(db_path, 'rb') as f:
            pg = f.read(PAGE_SZ)
        if len(pg) < PAGE_SZ:
            return False
        if pg[:15] == b'SQLite format 3':
            return True
        dec = cipher.decrypt_page(pg, 1)
        return dec[:16] == b'SQLite format 3\0' and dec[100] in (2, 5, 10, 13)
    except Exception:
        return False


def _wal_cksum(data, a, b, be):
    fmt = '>' if be else '<'
    for i in range(0, len(data), 8):
        x0, x1 = struct.unpack_from(fmt + '2I', data, i)
        a = (a + x0 + b) & 0xFFFFFFFF
        b = (b + x1 + a) & 0xFFFFFFFF
    return a, b


def prepare_plain_workfile(cipher: PageCipher, enc_db: str, work_db: str):
    """流式（4KB 缓冲）解密主库与 WAL 到临时工作文件，由临时 SQLite 原生回放。"""
    if os.path.exists(work_db):
        os.remove(work_db)
    with open(enc_db, 'rb') as fin, open(work_db, 'wb') as fout:
        pno = 1
        while True:
            buf = fin.read(PAGE_SZ)
            if not buf:
                break
            if buf[:15] == b'SQLite format 3':
                fout.write(buf)
            else:
                fout.write(cipher.decrypt_page(buf, pno))
            pno += 1
    # 合并 WAL
    wal_path = enc_db + '-wal'
    if os.path.exists(wal_path) and os.path.getsize(wal_path) > 32:
        out_wal = work_db + '-wal'
        cnt = 0
        with open(wal_path, 'rb') as fin, open(out_wal, 'wb') as fw:
            wh = fin.read(32)
            if len(wh) == 32:
                magic, _, psz = struct.unpack('>3I', wh[:12])
                if psz == PAGE_SZ:
                    be = (magic & 1) == 1
                    s1, s2 = struct.unpack('>2I', wh[16:24])
                    sa, sb = struct.unpack('>2I', wh[24:32])
                    fw.write(wh)
                    while True:
                        hdr = fin.read(24)
                        if len(hdr) < 24:
                            break
                        body = fin.read(PAGE_SZ)
                        if len(body) < PAGE_SZ:
                            body += b'\x00' * (PAGE_SZ - len(body))
                        pno, _, fs1, fs2 = struct.unpack('>4I', hdr[:16])
                        if fs1 == s1 and fs2 == s2 and 0 < pno < 10000000:
                            dpg = cipher.decrypt_page(body, pno)
                            sa, sb = _wal_cksum(hdr[:8] + dpg, sa, sb, be)
                            fw.write(hdr[:16] + struct.pack('>2I', sa, sb) + dpg)
                            cnt += 1
    con = sqlite3.connect(work_db, timeout=20)
    try:
        con.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    except Exception:
        pass
    con.close()
    for suf in ('-wal', '-shm'):
        if os.path.exists(work_db + suf):
            try: os.remove(work_db + suf)
            except OSError: pass


def clean_str(s: str) -> str:
    return ANSI_RE.sub('', s or '').strip()


def protobuf_fields(data: bytes):
    pos = 0
    out = []
    n = len(data)

    def rv():
        nonlocal pos
        v = 0
        sh = 0
        while pos < n and sh < 70:
            b = data[pos]
            pos += 1
            v |= (b & 127) << sh
            if b < 128:
                return v
            sh += 7
        raise ValueError('varint')

    while pos < n:
        tag = rv()
        f, w = tag >> 3, tag & 7
        if not f:
            raise ValueError('field')
        if w == 0:
            v = rv()
        elif w == 2:
            ln = rv()
            if ln < 0 or pos + ln > n:
                raise ValueError('truncated')
            v = data[pos:pos + ln]
            pos += ln
        elif w in (1, 5):
            sz = 8 if w == 1 else 4
            v = data[pos:pos + sz]
            pos += sz
        else:
            raise ValueError('wire')
        out.append((f, w, v))
    return out


def extract_msg_text(rb: bytes, mtype):
    texts = []
    try:
        top = protobuf_fields(rb)
    except Exception:
        top = []
    for f, w, v in top:
        if f != 1 or w != 2:
            continue
        try:
            segs = protobuf_fields(v)
        except Exception:
            continue
        if not any(f2 == 1 and w2 == 0 and v2 == 0 for f2, w2, v2 in segs):
            continue
        for f2, w2, v2 in segs:
            if f2 != 2 or w2 != 2:
                continue
            try:
                inner = protobuf_fields(v2)
            except Exception:
                continue
            for f3, w3, v3 in inner:
                if f3 == 1 and w3 == 2:
                    try:
                        s = v3.decode('utf-8')
                        if s.strip():
                            texts.append(s.strip())
                    except Exception:
                        pass
    if not texts:
        txt = rb.decode('utf-8', 'ignore')
        for seg in re.split(r'https?://\S+|mmbiz\.qpic\.cn\S+|fwwt_\S+', txt):
            seg = clean_str(seg)
            while seg and not (seg[0].isalnum() or '\u4e00' <= seg[0] <= '\u9fff' or seg[0] in '['):
                seg = seg[1:].strip()
            if len(seg) >= 2 and any('\u4e00' <= c <= '\u9fff' for c in seg):
                if not re.fullmatch(r'[\d;\s]{5,}', seg):
                    texts.append(seg)
    joined = ' '.join(dict.fromkeys(t for t in texts if t)).strip()
    hexratio = sum(1 for ch in joined if ch in '0123456789abcdef') / max(1, len(joined))
    if len(joined) > 50 and hexratio > 0.6:
        joined = ''
    if not joined:
        tm = {1: '图片', 2: '文本', 3: '文件', 4: '语音', 5: '视频', 14: '图片', 16: '语音', 22: '视频',
              1011: '系统提示', 1002: '系统通知', 1017: '群公告'}.get(mtype, str(mtype))
        return f'[媒体/非文本: {tm}]'
    return joined.replace('\n', ' ').replace('\r', ' ')


def ts_to_str(ts) -> str:
    try:
        ts = int(ts)
        if ts > 10**12:
            ts //= 1000
        return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S') if ts > 0 else ''
    except Exception:
        return ''


def parse_date_bound(s: str, is_end=False) -> int:
    s = (s or '').strip()
    if not s:
        return 0
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s):
        dt = datetime.datetime.strptime(s, '%Y-%m-%d')
        if is_end:
            dt = dt.replace(hour=23, minute=59, second=59)
        return int(dt.timestamp())
    try:
        return int(datetime.datetime.fromisoformat(s).timestamp())
    except Exception:
        return 0


class DatasetStore:
    def __init__(self, store_dir: str):
        self.store_dir = os.path.abspath(store_dir)
        os.makedirs(self.store_dir, exist_ok=True)
        self.meta_db = os.path.join(self.store_dir, 'datasets_meta.sqlite')
        self.cache_dir = os.path.join(self.store_dir, 'cache_sqlite')
        self.work_dir = os.path.join(self.store_dir, 'work_tmp')
        os.makedirs(self.cache_dir, exist_ok=True)
        os.makedirs(self.work_dir, exist_ok=True)
        self._init_meta()

    def _meta(self):
        c = sqlite3.connect(self.meta_db, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def _init_meta(self):
        with self._meta() as c:
            c.execute('''CREATE TABLE IF NOT EXISTS datasets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                data_dir TEXT NOT NULL,
                key_hex TEXT NOT NULL,
                cache_db TEXT NOT NULL,
                last_sync_at TEXT DEFAULT '',
                message_count INTEGER DEFAULT 0,
                session_count INTEGER DEFAULT 0,
                contact_count INTEGER DEFAULT 0,
                last_max_lid INTEGER DEFAULT 0
            )''')
            cols = [r[1] for r in c.execute('PRAGMA table_info(datasets)')]
            if 'last_max_lid' not in cols:
                c.execute('ALTER TABLE datasets ADD COLUMN last_max_lid INTEGER DEFAULT 0')
            c.commit()

    def list_datasets(self):
        with self._meta() as c:
            rows = [dict(r) for r in c.execute('SELECT * FROM datasets ORDER BY id DESC')]
        for r in rows:
            k = r.pop('key_hex', '')
            r['key_masked'] = (k[:4] + '…' + k[-4:]) if len(k) >= 8 else k
        return rows

    def get_dataset(self, pid: int):
        with self._meta() as c:
            r = c.execute('SELECT * FROM datasets WHERE id=?', (pid,)).fetchone()
        return dict(r) if r else None

    def add_dataset(self, name: str, data_dir: str, key_hex: str, verify=True):
        key_hex = re.sub(r'[^0-9a-fA-F]', '', key_hex or '').lower()
        if len(key_hex) != 32:
            raise ValueError('Key 需要为 32 位十六进制（16 字节）')
        data_dir = os.path.abspath(os.path.expanduser(data_dir))
        if not os.path.isdir(data_dir):
            raise ValueError(f'目录不存在: {data_dir}')
        info_db = self._find_db(data_dir, 'Info.db')
        if verify:
            if not info_db:
                raise ValueError('目录下未找到 Messages1/Info.db，请确认填写的是账号数据目录')
            if not verify_key_against_db(PageCipher(bytes.fromhex(key_hex)), info_db):
                raise ValueError('Key 校验失败：无法解开该目录下的 Info.db（Key 与目录不匹配）')
        # 若已有同目录同 Key 的数据集，直接复用
        with self._meta() as c:
            ex = c.execute('SELECT id FROM datasets WHERE data_dir=? AND key_hex=?', (data_dir, key_hex)).fetchone()
            if ex:
                return ex['id']
        cache_db = os.path.join(self.cache_dir, f'cache_{int(time.time()*1000)}.sqlite')
        with self._meta() as c:
            cur = c.execute('INSERT INTO datasets(name, data_dir, key_hex, cache_db) VALUES (?,?,?,?)',
                            (name or '企微数据集', data_dir, key_hex, cache_db))
            c.commit()
            return cur.lastrowid

    def delete_dataset(self, pid: int):
        d = self.get_dataset(pid)
        if not d:
            return
        with self._meta() as c:
            c.execute('DELETE FROM datasets WHERE id=?', (pid,))
            c.commit()
        for fp in (d['cache_db'], d['cache_db'] + '-wal', d['cache_db'] + '-shm'):
            if os.path.exists(fp):
                try: os.remove(fp)
                except OSError: pass

    @staticmethod
    def _find_db(data_dir: str, fname: str):
        for rel in [os.path.join('Messages1', fname), fname]:
            fp = os.path.join(data_dir, rel)
            if os.path.isfile(fp):
                return fp
        if os.path.isdir(data_dir):
            for d in os.listdir(data_dir):
                fp = os.path.join(data_dir, d, 'Messages1', fname)
                if os.path.isfile(fp):
                    return fp
        return None

    @staticmethod
    def _init_cache_tables(c):
        c.executescript('''
            PRAGMA journal_mode=OFF;
            PRAGMA synchronous=NORMAL;
            CREATE TABLE IF NOT EXISTS sessions (
                conv_id INTEGER PRIMARY KEY, name TEXT, last_time INTEGER DEFAULT 0, last_time_str TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS contacts (rid INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE IF NOT EXISTS messages (
                msg_id INTEGER PRIMARY KEY AUTOINCREMENT,
                src_lid INTEGER UNIQUE, conv_id INTEGER, sender_id INTEGER, sender TEXT,
                send_time INTEGER, send_time_str TEXT, seq INTEGER, msg_type INTEGER, content TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_m_conv ON messages(conv_id, send_time);
            CREATE INDEX IF NOT EXISTS idx_m_time ON messages(send_time);
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                content, sender, content='messages', content_rowid='msg_id', tokenize='trigram'
            );
        ''')

    def sync_dataset(self, pid: int, full: bool = False, auto_schedule: bool = False):
        """首次全量，后续按 LID 游标增量写入缓存 SQLite。"""
        d = self.get_dataset(pid)
        if not d:
            raise ValueError(f'数据集 {pid} 不存在')
        cipher = PageCipher(bytes.fromhex(d['key_hex']))
        cache_db = d['cache_db']
        last_lid = int(d.get('last_max_lid') or 0)
        do_full = bool(full or last_lid <= 0 or not os.path.exists(cache_db))

        if do_full:
            for fp in (cache_db, cache_db + '-wal', cache_db + '-shm'):
                if os.path.exists(fp):
                    os.remove(fp)

        conn = sqlite3.connect(cache_db, timeout=60)
        self._init_cache_tables(conn)
        if do_full:
            conn.execute('DELETE FROM messages')
            conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('delete-all')")
            conn.commit()

        # 通讯录小表全量刷新
        contact_n = 0
        ses_src = self._find_db(d['data_dir'], 'Session.db')
        w_ses = os.path.join(self.work_dir, f'ses_{pid}.db')
        if ses_src and os.path.exists(ses_src):
            prepare_plain_workfile(cipher, ses_src, w_ses)
            try:
                sc = sqlite3.connect(f'file:{w_ses}?mode=ro', uri=True)
                t = [r[0] for r in sc.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                if 'USER' in t:
                    b = []
                    for r in sc.execute('SELECT RID, name FROM USER'):
                        b.append((r[0], clean_str(r[1])))
                        if len(b) >= 500:
                            conn.executemany('INSERT OR REPLACE INTO contacts VALUES (?,?)', b)
                            b.clear()
                    if b: conn.executemany('INSERT OR REPLACE INTO contacts VALUES (?,?)', b)
                    conn.commit()
                sc.close()
            except Exception:
                pass
            finally:
                if os.path.exists(w_ses):
                    try: os.remove(w_ses)
                    except OSError: pass
        contact_n = conn.execute('SELECT count(*) FROM contacts').fetchone()[0]

        info_src = self._find_db(d['data_dir'], 'Info.db')
        w_info = os.path.join(self.work_dir, f'info_{pid}.db')
        prepare_plain_workfile(cipher, info_src, w_info)

        ic = sqlite3.connect(f'file:{w_info}?mode=ro', uri=True)
        tabs = [r[0] for r in ic.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        if 'CONVERSATION' in tabs:
            b = []
            for r in ic.execute('SELECT RID, name, modify_time FROM CONVERSATION'):
                b.append((r[0], clean_str(r[1]), r[2], ts_to_str(r[2])))
                if len(b) >= 500:
                    conn.executemany('INSERT OR REPLACE INTO sessions VALUES (?,?,?,?)', b)
                    b.clear()
            if b: conn.executemany('INSERT OR REPLACE INTO sessions VALUES (?,?,?,?)', b)
            conn.commit()

        added = 0
        max_lid_now = last_lid
        if 'MESSAGE' in tabs:
            if do_full:
                sql = 'SELECT LID, conv_id, sender_id, send_time, seq, content_type, content FROM MESSAGE ORDER BY LID'
                args = []
            else:
                sql = 'SELECT LID, conv_id, sender_id, send_time, seq, content_type, content FROM MESSAGE WHERE LID>? ORDER BY LID'
                args = [last_lid]
            cur = ic.execute(sql, args)
            batch = []
            while True:
                rows = cur.fetchmany(500)
                if not rows:
                    break
                parsed = []
                for r in rows:
                    src_lid, conv_id, sender_id, send_time, seq, mtype, content = r
                    if isinstance(content, str):
                        try: rb = bytes.fromhex(content)
                        except Exception: rb = content.encode()
                    elif isinstance(content, bytes): rb = content
                    else: rb = b''
                    parsed.append((src_lid, conv_id, sender_id, send_time, seq, mtype, extract_msg_text(rb, mtype)))
                    if src_lid and src_lid > max_lid_now:
                        max_lid_now = src_lid
                # 关联 sender 名（SQL 小批量查）
                ids = list({p[2] for p in parsed})
                cmap = {}
                for i in range(0, len(ids), 400):
                    ch = ids[i:i + 400]
                    ph = ','.join('?' * len(ch))
                    for cr in conn.execute(f'SELECT rid, name FROM contacts WHERE rid IN ({ph})', ch):
                        cmap[cr[0]] = cr[1]
                for p in parsed:
                    sender = cmap.get(p[2]) or str(p[2])
                    before = conn.execute('SELECT changes()').fetchone()[0]
                    cur2 = conn.execute(
                        'INSERT OR IGNORE INTO messages(src_lid, conv_id, sender_id, sender, send_time, send_time_str, seq, msg_type, content) VALUES (?,?,?,?,?,?,?,?,?)',
                        (p[0], p[1], p[2], sender, p[3], ts_to_str(p[3]), p[4], p[5], p[6]))
                    if cur2.rowcount > 0:
                        conn.execute('INSERT INTO messages_fts(rowid, content, sender) VALUES (?,?,?)',
                                     (cur2.lastrowid, p[6], sender))
                        added += 1
                conn.commit()
        ic.close()
        conn.close()
        for suffix in ('', '-wal', '-shm'):
            fp = w_info + suffix
            if os.path.exists(fp):
                try: os.remove(fp)
                except OSError: pass

        total_n = self._cache_query(cache_db, 'SELECT count(*) FROM messages', one=True)[0]
        ses_n = self._cache_query(cache_db, 'SELECT count(*) FROM sessions', one=True)[0]
        now = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        with self._meta() as c:
            c.execute('UPDATE datasets SET last_sync_at=?, message_count=?, session_count=?, contact_count=?, last_max_lid=? WHERE id=?',
                      (now, total_n, ses_n, contact_n, max_lid_now, pid))
            c.commit()
        return {'dataset_id': pid, 'mode': 'full' if do_full else 'incremental',
                'added_messages': added, 'total_messages': total_n, 'last_sync_at': now}

    @staticmethod
    def _cache_query(cache_db, sql, params=(), one=False):
        c = sqlite3.connect(f'file:{os.path.abspath(cache_db)}?mode=ro', uri=True, timeout=15)
        try:
            r = c.execute(sql, params)
            return r.fetchone() if one else r.fetchall()
        finally:
            c.close()

    def _open_ro(self, pid):
        d = self.get_dataset(pid)
        if not d or not os.path.exists(d['cache_db']):
            raise ValueError(f'数据集 {pid} 尚未同步到本地缓存库')
        c = sqlite3.connect(f'file:{os.path.abspath(d["cache_db"])}?mode=ro', uri=True, timeout=15)
        return c, d

    # ────────────────────────── MCP 只读缓存查询接口（SQL 分页） ──────────────────────────

    def list_sessions(self, pid, keyword='', limit=50, offset=0):
        c, _ = self._open_ro(pid)
        try:
            kw = f'%{keyword}%'
            rows = c.execute('''SELECT s.conv_id, s.name, s.last_time_str,
                                (SELECT count(*) FROM messages m WHERE m.conv_id=s.conv_id)
                                FROM sessions s WHERE s.name LIKE ? ORDER BY s.last_time DESC LIMIT ? OFFSET ?''',
                             (kw, min(limit, 200), max(offset, 0))).fetchall()
            return [{'conv_id': r[0], 'name': r[1], 'last_time': r[2], 'message_count': r[3]} for r in rows]
        finally:
            c.close()

    def read_session(self, pid, session, start_date='', end_date='', sender='', limit=100, offset=0):
        c, _ = self._open_ro(pid)
        try:
            q = str(session).strip()
            srows = c.execute('SELECT conv_id, name FROM sessions WHERE name LIKE ? OR CAST(conv_id AS TEXT)=? LIMIT 5',
                              (f'%{q}%', q)).fetchall()
            if not srows:
                return {'error': f'未找到包含「{session}」的会话，请先调用 list_sessions'}
            cids = [r[0] for r in srows]
            cmap = {r[0]: r[1] for r in srows}
            ph = ','.join('?' * len(cids))
            where = [f'conv_id IN ({ph})']
            params = list(cids)
            t1, t2 = parse_date_bound(start_date, False), parse_date_bound(end_date, True)
            if t1: where.append('send_time>=?'); params.append(t1)
            if t2: where.append('send_time<=?'); params.append(t2)
            if sender: where.append('sender LIKE ?'); params.append(f'%{sender}%')
            wsql = ' AND '.join(where)
            total = c.execute(f'SELECT count(*) FROM messages WHERE {wsql}', params).fetchone()[0]
            lim = min(max(1, limit), 500)
            off = max(0, offset)
            rows = c.execute(f'SELECT conv_id, sender, send_time_str, msg_type, content FROM messages WHERE {wsql} ORDER BY send_time, seq LIMIT ? OFFSET ?',
                             params + [lim, off]).fetchall()
            msgs = [{'time': r[2], 'sender': r[1], 'type': r[3], 'content': r[4], 'conversation': cmap.get(r[0], '')} for r in rows]
            return {'total_matching': total, 'offset': off, 'returned': len(msgs),
                    'next_offset': off + len(msgs) if off + len(msgs) < total else None, 'messages': msgs}
        finally:
            c.close()

    def search_messages(self, pid, keyword, session='', start_date='', end_date='', limit=50, offset=0):
        c, _ = self._open_ro(pid)
        try:
            kw = keyword.strip()
            params = []
            if len(kw) >= 3:
                join = 'JOIN messages_fts f ON f.rowid = m.msg_id'
                cond = 'f MATCH ?'
                params.append('"' + kw.replace('"', '""') + '"')
            else:
                join = ''
                cond = 'm.content LIKE ?'
                params.append(f'%{kw}%')
            if session:
                cond += ' AND m.conv_id IN (SELECT conv_id FROM sessions WHERE name LIKE ?)'
                params.append(f'%{session}%')
            t1, t2 = parse_date_bound(start_date, False), parse_date_bound(end_date, True)
            if t1: cond += ' AND m.send_time>=?'; params.append(t1)
            if t2: cond += ' AND m.send_time<=?'; params.append(t2)
            lim = min(max(1, limit), 200)
            off = max(0, offset)
            rows = c.execute(f'''SELECT m.send_time_str, s.name, m.sender, m.msg_type, m.content
                                 FROM messages m {join} LEFT JOIN sessions s ON s.conv_id=m.conv_id
                                 WHERE {cond} ORDER BY m.send_time DESC LIMIT ? OFFSET ?''',
                             params + [lim, off]).fetchall()
            res = [{'time': r[0], 'conversation': r[1] or '', 'sender': r[2], 'type': r[3], 'content': r[4]} for r in rows]
            return {'returned': len(res), 'offset': off, 'results': res}
        finally:
            c.close()

    def session_stats(self, pid, session, start_date='', end_date=''):
        c, _ = self._open_ro(pid)
        try:
            cids = [r[0] for r in c.execute('SELECT conv_id FROM sessions WHERE name LIKE ?', (f'%{session}%',)).fetchall()]
            if not cids:
                return {'error': '未找到会话'}
            ph = ','.join('?' * len(cids))
            params = list(cids)
            extra = ''
            t1, t2 = parse_date_bound(start_date, False), parse_date_bound(end_date, True)
            if t1: extra += ' AND send_time>=?'; params.append(t1)
            if t2: extra += ' AND send_time<=?'; params.append(t2)
            sp = c.execute(f'SELECT sender, count(*) c FROM messages WHERE conv_id IN ({ph}) {extra} GROUP BY sender ORDER BY c DESC LIMIT 20', params).fetchall()
            total = c.execute(f'SELECT count(*) FROM messages WHERE conv_id IN ({ph}) {extra}', params).fetchone()[0]
            return {'session': session, 'total': total, 'top_speakers': {k: v for k, v in sp}}
        finally:
            c.close()
