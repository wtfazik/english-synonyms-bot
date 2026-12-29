import sqlite3
import time
import unicodedata
from pathlib import Path

def normalize(word):
    return " ".join(unicodedata.normalize("NFKC",word).casefold().replace("ё","е").split())

class DB:
    def __init__(self,path,admins=()):
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.conn=sqlite3.connect(path)
        self.conn.row_factory=sqlite3.Row
        self.conn.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users (
          id INTEGER PRIMARY KEY, allowed INTEGER DEFAULT 0, requested REAL DEFAULT 0,
          daily INTEGER DEFAULT 1, timezone TEXT, send_time TEXT DEFAULT '09:00',
          level TEXT DEFAULT 'B1', topics TEXT DEFAULT 'повседневная жизнь',
          translation TEXT DEFAULT 'full', word_count INTEGER DEFAULT 3,
          levels TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS history (
          user_id INTEGER, word TEXT, PRIMARY KEY(user_id,word));
        CREATE TABLE IF NOT EXISTS deliveries (
          user_id INTEGER, day TEXT, slot INTEGER, word TEXT, status TEXT,
          PRIMARY KEY(user_id,day,slot));
        """)
        columns={row[1] for row in self.conn.execute("PRAGMA table_info(users)")}
        if "levels" not in columns:
            self.conn.execute("ALTER TABLE users ADD COLUMN levels TEXT DEFAULT ''")
            self.conn.commit()
        for uid in admins:
            self.user(uid)
            self.update(uid,allowed=1)
    def user(self,uid):
        self.conn.execute("INSERT OR IGNORE INTO users(id) VALUES (?)",(uid,))
        self.conn.commit()
        return dict(self.conn.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone())
    def update(self,uid,**fields):
        permitted={"allowed","requested","daily","timezone","send_time","level","topics","translation","word_count","levels"}
        if not fields or not set(fields)<=permitted:
            raise ValueError("Invalid fields")
        self.user(uid)
        self.conn.execute("UPDATE users SET "+",".join(k+"=?" for k in fields)+" WHERE id=?",(*fields.values(),uid))
        self.conn.commit()
    def request(self,uid):
        user=self.user(uid)
        if time.time()-user["requested"]<3600:
            return False
        self.update(uid,requested=time.time())
        return True
    def users(self):
        return [dict(x) for x in self.conn.execute("SELECT * FROM users ORDER BY id")]
    def seen(self,uid):
        return [x[0] for x in self.conn.execute("SELECT word FROM history WHERE user_id=?",(uid,))]
    def remember(self,uid,word):
        self.conn.execute("INSERT OR IGNORE INTO history VALUES (?,?)",(uid,normalize(word)))
        self.conn.commit()
    def claim(self,uid,day,slot,word):
        try:
            with self.conn:
                self.conn.execute("INSERT INTO deliveries VALUES (?,?,?,?,?)",(uid,day,slot,word,"reserved"))
                self.conn.execute("INSERT OR IGNORE INTO history VALUES (?,?)",(uid,normalize(word)))
            return True
        except sqlite3.IntegrityError:
            return False
    def claimed(self,uid,day,slot):
        return self.conn.execute("SELECT 1 FROM deliveries WHERE user_id=? AND day=? AND slot=?",(uid,day,slot)).fetchone() is not None
    def delivered(self,uid,day,slot,status):
        self.conn.execute("UPDATE deliveries SET status=? WHERE user_id=? AND day=? AND slot=?",(status,uid,day,slot))
        self.conn.commit()

