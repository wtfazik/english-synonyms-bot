import json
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
        CREATE TABLE IF NOT EXISTS quizzes (
          token TEXT PRIMARY KEY, user_id INTEGER, answer TEXT, context TEXT,
          expires_at REAL, options_json TEXT, question TEXT);
        CREATE TABLE IF NOT EXISTS card_actions (
          token TEXT PRIMARY KEY, user_id INTEGER, word TEXT, sense TEXT,
          top_en TEXT, top_tr TEXT, cefr TEXT, snippet TEXT,
          reported INTEGER DEFAULT 0, created_at REAL);
        CREATE TABLE IF NOT EXISTS vocab (
          user_id INTEGER, norm_word TEXT, display_word TEXT, translation TEXT,
          sense TEXT, cefr TEXT, added_at REAL,
          PRIMARY KEY(user_id,norm_word));
        CREATE TABLE IF NOT EXISTS activity (
          user_id INTEGER, day TEXT, cards_count INTEGER DEFAULT 0,
          PRIMARY KEY(user_id,day));
        CREATE TABLE IF NOT EXISTS quiz_results (
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, word TEXT,
          correct INTEGER, created_at REAL);
        CREATE TABLE IF NOT EXISTS feedback (
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, word TEXT,
          sense TEXT, snippet TEXT, status TEXT DEFAULT 'open',
          created_at REAL, repair_note TEXT DEFAULT '');
        CREATE TABLE IF NOT EXISTS card_cache (
          cache_key TEXT PRIMARY KEY, payload_json TEXT,
          expires_at REAL, created_at REAL);
        CREATE TABLE IF NOT EXISTS lexical_cache (
          cache_key TEXT PRIMARY KEY, payload_json TEXT,
          expires_at REAL, created_at REAL);
        CREATE TABLE IF NOT EXISTS audio_cache (
          cache_key TEXT PRIMARY KEY, model TEXT, audio_bytes BLOB,
          telegram_file_id TEXT DEFAULT '', created_at REAL);
        CREATE TABLE IF NOT EXISTS deepgram_usage (
          slot INTEGER PRIMARY KEY, requests INTEGER DEFAULT 0,
          chars INTEGER DEFAULT 0, cache_hits INTEGER DEFAULT 0,
          errors INTEGER DEFAULT 0, est_usd REAL DEFAULT 0.0,
          updated_at REAL, stt_requests INTEGER DEFAULT 0,
          stt_seconds REAL DEFAULT 0.0);
        CREATE TABLE IF NOT EXISTS practice_sessions (
          user_id INTEGER PRIMARY KEY, target_text TEXT,
          ipa TEXT DEFAULT '', source_token TEXT DEFAULT '',
          expires_at REAL);
        CREATE TABLE IF NOT EXISTS pronunciation_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER,
          target_text TEXT, transcript TEXT, score INTEGER,
          created_at REAL);
        """)
        columns={row[1] for row in self.conn.execute("PRAGMA table_info(users)")}
        if "levels" not in columns:
            self.conn.execute("ALTER TABLE users ADD COLUMN levels TEXT DEFAULT ''")
            self.conn.commit()
        action_cols={row[1] for row in self.conn.execute("PRAGMA table_info(card_actions)")}
        if "audio_url" not in action_cols:
            self.conn.execute("ALTER TABLE card_actions ADD COLUMN audio_url TEXT DEFAULT ''")
            self.conn.commit()
        if "example_word" not in action_cols:
            self.conn.execute("ALTER TABLE card_actions ADD COLUMN example_word TEXT DEFAULT ''")
            self.conn.commit()
        if "tts_items_json" not in action_cols:
            self.conn.execute("ALTER TABLE card_actions ADD COLUMN tts_items_json TEXT DEFAULT ''")
            self.conn.commit()
        dg_cols={row[1] for row in self.conn.execute("PRAGMA table_info(deepgram_usage)")}
        if "stt_requests" not in dg_cols:
            self.conn.execute("ALTER TABLE deepgram_usage ADD COLUMN stt_requests INTEGER DEFAULT 0")
            self.conn.commit()
        if "stt_seconds" not in dg_cols:
            self.conn.execute("ALTER TABLE deepgram_usage ADD COLUMN stt_seconds REAL DEFAULT 0.0")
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
    def save_quiz(self,token,uid,answer,context,ttl,options,question,now=None,max_rows=500):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute("DELETE FROM quizzes WHERE expires_at<=?",(ts,))
            self.conn.execute(
                "INSERT OR REPLACE INTO quizzes(token,user_id,answer,context,expires_at,options_json,question) VALUES (?,?,?,?,?,?,?)",
                (token,uid,answer,context,ts+ttl,json.dumps(options,ensure_ascii=False),question))
            self.conn.execute(
                "DELETE FROM quizzes WHERE token NOT IN (SELECT token FROM quizzes ORDER BY expires_at DESC LIMIT ?)",
                (max_rows,))
    def get_quiz(self,token):
        row=self.conn.execute("SELECT * FROM quizzes WHERE token=?",(token,)).fetchone()
        if not row:
            return None
        return {
            "token":row["token"],
            "user_id":row["user_id"],
            "answer":row["answer"],
            "context":row["context"],
            "expires_at":row["expires_at"],
            "options":json.loads(row["options_json"]),
            "question":row["question"],
        }
    def delete_quiz(self,token):
        self.conn.execute("DELETE FROM quizzes WHERE token=?",(token,))
        self.conn.commit()
    def save_card_action(self,token,uid,word,sense,top_en,top_tr,cefr,snippet,now=None,max_rows=500,audio_url="",example_word="",tts_items_json=""):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO card_actions(token,user_id,word,sense,top_en,top_tr,cefr,snippet,reported,created_at,audio_url,example_word,tts_items_json) VALUES (?,?,?,?,?,?,?,?,0,?,?,?,?)",
                (token,uid,word,sense,top_en,top_tr,cefr,snippet[:400],ts,audio_url[:400],example_word[:80],tts_items_json[:2400]))
            self.conn.execute(
                "DELETE FROM card_actions WHERE token NOT IN (SELECT token FROM card_actions ORDER BY created_at DESC LIMIT ?)",
                (max_rows,))
    def get_card_action(self,token):
        row=self.conn.execute("SELECT * FROM card_actions WHERE token=?",(token,)).fetchone()
        return dict(row) if row else None
    def mark_feedback_reported(self,token):
        with self.conn:
            cur=self.conn.execute("UPDATE card_actions SET reported=1 WHERE token=? AND reported=0",(token,))
            return cur.rowcount>0
    def add_vocab(self,uid,word,translation="",sense="",cefr=""):
        key=normalize(word)
        if not key:
            return False
        with self.conn:
            cur=self.conn.execute(
                "INSERT OR IGNORE INTO vocab(user_id,norm_word,display_word,translation,sense,cefr,added_at) VALUES (?,?,?,?,?,?,?)",
                (uid,key,word.strip(),translation.strip(),sense.strip(),cefr.strip(),time.time()))
            return cur.rowcount>0
    def remove_vocab(self,uid,word):
        with self.conn:
            cur=self.conn.execute("DELETE FROM vocab WHERE user_id=? AND norm_word=?",(uid,normalize(word)))
            return cur.rowcount>0
    def remove_vocab_by_rowid(self,uid,rowid):
        with self.conn:
            cur=self.conn.execute("DELETE FROM vocab WHERE user_id=? AND rowid=?",(uid,rowid))
            return cur.rowcount>0
    def has_vocab(self,uid,word):
        return self.conn.execute(
            "SELECT 1 FROM vocab WHERE user_id=? AND norm_word=?",(uid,normalize(word))).fetchone() is not None
    def list_vocab(self,uid,limit=8,offset=0):
        rows=self.conn.execute(
            "SELECT rowid,norm_word,display_word,translation,sense,cefr,added_at FROM vocab WHERE user_id=? ORDER BY added_at DESC, rowid DESC LIMIT ? OFFSET ?",
            (uid,limit,offset)).fetchall()
        return [dict(r) for r in rows]
    def vocab_count(self,uid):
        return self.conn.execute("SELECT count(*) FROM vocab WHERE user_id=?",(uid,)).fetchone()[0]
    def record_activity(self,uid,day):
        with self.conn:
            self.conn.execute(
                "INSERT INTO activity(user_id,day,cards_count) VALUES (?,?,1) ON CONFLICT(user_id,day) DO UPDATE SET cards_count=cards_count+1",
                (uid,day))
    def activity_days(self,uid):
        rows=self.conn.execute("SELECT day FROM activity WHERE user_id=? ORDER BY day DESC",(uid,)).fetchall()
        return [r[0] for r in rows]
    def record_quiz_result(self,uid,word,correct):
        with self.conn:
            self.conn.execute(
                "INSERT INTO quiz_results(user_id,word,correct,created_at) VALUES (?,?,?,?)",
                (uid,word,int(bool(correct)),time.time()))
    def quiz_stats(self,uid):
        row=self.conn.execute(
            "SELECT count(*), coalesce(sum(correct),0) FROM quiz_results WHERE user_id=?",(uid,)).fetchone()
        return int(row[0]),int(row[1])
    def add_feedback(self,uid,word,sense,snippet):
        with self.conn:
            cur=self.conn.execute(
                "INSERT INTO feedback(user_id,word,sense,snippet,status,created_at,repair_note) VALUES (?,?,?,?, 'open', ?, '')",
                (uid,word,sense,snippet[:400],time.time()))
            return int(cur.lastrowid)
    def update_feedback(self,feedback_id,status,repair_note=""):
        with self.conn:
            cur=self.conn.execute(
                "UPDATE feedback SET status=?, repair_note=? WHERE id=?",(status,repair_note[:300],feedback_id))
            return cur.rowcount>0
    def list_feedback(self,limit=15,only_open=False):
        where="WHERE status!='resolved'" if only_open else ""
        rows=self.conn.execute(
            f"SELECT * FROM feedback {where} ORDER BY id DESC LIMIT ?",(limit,)).fetchall()
        return [dict(r) for r in rows]
    def feedback_counts(self):
        row=self.conn.execute(
            "SELECT count(*), coalesce(sum(CASE WHEN status!='resolved' THEN 1 ELSE 0 END),0) FROM feedback").fetchone()
        return int(row[0]),int(row[1])
    def get_cached_card(self,cache_key,now=None):
        ts=time.time() if now is None else now
        row=self.conn.execute(
            "SELECT payload_json FROM card_cache WHERE cache_key=? AND expires_at>?",(cache_key,ts)).fetchone()
        return row[0] if row else None
    def save_cached_card(self,cache_key,payload_json,ttl=14*86400,now=None,max_rows=1000):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute("DELETE FROM card_cache WHERE expires_at<=?",(ts,))
            self.conn.execute(
                "INSERT OR REPLACE INTO card_cache(cache_key,payload_json,expires_at,created_at) VALUES (?,?,?,?)",
                (cache_key,payload_json,ts+ttl,ts))
            self.conn.execute(
                "DELETE FROM card_cache WHERE cache_key NOT IN (SELECT cache_key FROM card_cache ORDER BY created_at DESC LIMIT ?)",
                (max_rows,))
    def today_cards(self,uid,day):
        row=self.conn.execute(
            "SELECT cards_count FROM activity WHERE user_id=? AND day=?",(uid,day)).fetchone()
        return int(row[0]) if row else 0
    def next_quiz(self,uid,now=None):
        ts=time.time() if now is None else now
        row=self.conn.execute(
            "SELECT * FROM quizzes WHERE user_id=? AND expires_at>? ORDER BY expires_at DESC LIMIT 1",
            (uid,ts)).fetchone()
        if not row:
            return None
        return {
            "token":row["token"],
            "user_id":row["user_id"],
            "answer":row["answer"],
            "context":row["context"],
            "expires_at":row["expires_at"],
            "options":json.loads(row["options_json"]),
            "question":row["question"],
        }
    def all_vocab(self,uid,limit=100):
        rows=self.conn.execute(
            "SELECT rowid,norm_word,display_word,translation,sense,cefr,added_at FROM vocab WHERE user_id=? ORDER BY added_at DESC, rowid DESC LIMIT ?",
            (uid,limit)).fetchall()
        return [dict(r) for r in rows]
    def vocab_by_rowid(self,uid,rowid):
        row=self.conn.execute(
            "SELECT rowid,norm_word,display_word,translation,sense,cefr,added_at FROM vocab WHERE user_id=? AND rowid=?",
            (uid,rowid)).fetchone()
        return dict(row) if row else None
    def users_page(self,limit=6,offset=0):
        rows=self.conn.execute("SELECT * FROM users ORDER BY id LIMIT ? OFFSET ?",(limit,offset)).fetchall()
        return [dict(r) for r in rows]
    def user_count(self):
        return int(self.conn.execute("SELECT count(*) FROM users").fetchone()[0])
    def pending_requests(self,limit=5):
        rows=self.conn.execute(
            "SELECT * FROM users WHERE requested>0 AND allowed=0 ORDER BY requested DESC LIMIT ?",(limit,)).fetchall()
        return [dict(r) for r in rows]
    def pending_request_count(self):
        return int(self.conn.execute("SELECT count(*) FROM users WHERE requested>0 AND allowed=0").fetchone()[0])
    def get_lexical_cache(self,cache_key,now=None):
        ts=time.time() if now is None else now
        row=self.conn.execute(
            "SELECT payload_json FROM lexical_cache WHERE cache_key=? AND expires_at>?",(cache_key,ts)).fetchone()
        return json.loads(row[0]) if row else None
    def save_lexical_cache(self,cache_key,payload,ttl=30*86400,now=None,max_rows=2000):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute("DELETE FROM lexical_cache WHERE expires_at<=?",(ts,))
            self.conn.execute(
                "INSERT OR REPLACE INTO lexical_cache(cache_key,payload_json,expires_at,created_at) VALUES (?,?,?,?)",
                (cache_key,json.dumps(payload,ensure_ascii=False),ts+ttl,ts))
            self.conn.execute(
                "DELETE FROM lexical_cache WHERE cache_key NOT IN (SELECT cache_key FROM lexical_cache ORDER BY created_at DESC LIMIT ?)",
                (max_rows,))
    def get_audio_cache(self,cache_key):
        row=self.conn.execute(
            "SELECT cache_key,model,audio_bytes,telegram_file_id,created_at FROM audio_cache WHERE cache_key=?",
            (cache_key,)).fetchone()
        return dict(row) if row else None
    def save_audio_cache(self,cache_key,model,audio_bytes,now=None,max_rows=600):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO audio_cache(cache_key,model,audio_bytes,telegram_file_id,created_at) VALUES (?,?,?,?,?)",
                (cache_key,model,sqlite3.Binary(audio_bytes),"",ts))
            self.conn.execute(
                "DELETE FROM audio_cache WHERE cache_key NOT IN (SELECT cache_key FROM audio_cache ORDER BY created_at DESC LIMIT ?)",
                (max_rows,))
    def set_audio_file_id(self,cache_key,file_id):
        with self.conn:
            self.conn.execute(
                "UPDATE audio_cache SET telegram_file_id=? WHERE cache_key=?",
                (file_id,cache_key))
    def record_deepgram_usage(self,slot,*,requests=0,chars=0,cache_hits=0,errors=0,est_usd=0.0,stt_requests=0,stt_seconds=0.0,now=None):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute(
                """INSERT INTO deepgram_usage(slot,requests,chars,cache_hits,errors,est_usd,updated_at,stt_requests,stt_seconds)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(slot) DO UPDATE SET
                     requests=requests+excluded.requests,
                     chars=chars+excluded.chars,
                     cache_hits=cache_hits+excluded.cache_hits,
                     errors=errors+excluded.errors,
                     est_usd=est_usd+excluded.est_usd,
                     updated_at=excluded.updated_at,
                     stt_requests=stt_requests+excluded.stt_requests,
                     stt_seconds=stt_seconds+excluded.stt_seconds""",
                (int(slot),int(requests),int(chars),int(cache_hits),int(errors),float(est_usd),ts,int(stt_requests),float(stt_seconds)))
    def deepgram_usage_rows(self):
        rows=self.conn.execute("SELECT * FROM deepgram_usage ORDER BY slot").fetchall()
        return [dict(r) for r in rows]
    def audio_cache_stats(self):
        row=self.conn.execute(
            "SELECT count(*), coalesce(sum(length(audio_bytes)),0) FROM audio_cache").fetchone()
        return int(row[0]),int(row[1])
    def set_practice_target(self,uid,target_text,ipa="",source_token="",ttl=600,now=None):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO practice_sessions(user_id,target_text,ipa,source_token,expires_at) VALUES (?,?,?,?,?)",
                (int(uid),target_text[:200],ipa[:80],source_token[:32],ts+ttl))
    def get_practice_target(self,uid,now=None):
        ts=time.time() if now is None else now
        row=self.conn.execute(
            "SELECT user_id,target_text,ipa,source_token,expires_at FROM practice_sessions WHERE user_id=? AND expires_at>?",
            (int(uid),ts)).fetchone()
        return dict(row) if row else None
    def clear_practice_target(self,uid):
        with self.conn:
            self.conn.execute("DELETE FROM practice_sessions WHERE user_id=?",(int(uid),))
    def record_pronunciation(self,uid,target_text,transcript,score,now=None,max_rows=500):
        ts=time.time() if now is None else now
        with self.conn:
            self.conn.execute(
                "INSERT INTO pronunciation_attempts(user_id,target_text,transcript,score,created_at) VALUES (?,?,?,?,?)",
                (int(uid),target_text[:200],transcript[:250],max(0,min(100,int(score))),ts))
            self.conn.execute(
                "DELETE FROM pronunciation_attempts WHERE id NOT IN (SELECT id FROM pronunciation_attempts ORDER BY id DESC LIMIT ?)",
                (max_rows,))
    def pronunciation_stats(self,uid):
        row=self.conn.execute(
            "SELECT count(*), coalesce(avg(score),0), coalesce(max(score),0) FROM pronunciation_attempts WHERE user_id=?",
            (int(uid),)).fetchone()
        return int(row[0]),round(float(row[1]),1),int(row[2])
    def cache_summary(self):
        cards=int(self.conn.execute("SELECT count(*) FROM card_cache").fetchone()[0])
        lexical=int(self.conn.execute("SELECT count(*) FROM lexical_cache").fetchone()[0])
        audio_count,audio_bytes=self.audio_cache_stats()
        sessions=int(self.conn.execute("SELECT count(*) FROM practice_sessions").fetchone()[0])
        quizzes=int(self.conn.execute("SELECT count(*) FROM quizzes").fetchone()[0])
        pron_rows=int(self.conn.execute("SELECT count(*) FROM pronunciation_attempts").fetchone()[0])
        return {
            "card_cache":cards,
            "lexical_cache":lexical,
            "audio_cache":audio_count,
            "audio_bytes":audio_bytes,
            "practice_sessions":sessions,
            "quizzes":quizzes,
            "pron_rows":pron_rows,
        }
    def clear_card_cache(self):
        with self.conn:
            cur=self.conn.execute("DELETE FROM card_cache")
            return int(cur.rowcount or 0)
    def clear_lexical_cache(self):
        with self.conn:
            cur=self.conn.execute("DELETE FROM lexical_cache")
            return int(cur.rowcount or 0)
    def cleanup_expired_sessions(self,now=None):
        ts=time.time() if now is None else now
        with self.conn:
            q=self.conn.execute("DELETE FROM quizzes WHERE expires_at<=?",(ts,)).rowcount or 0
            p=self.conn.execute("DELETE FROM practice_sessions WHERE expires_at<=?",(ts,)).rowcount or 0
            c=self.conn.execute("DELETE FROM card_cache WHERE expires_at<=?",(ts,)).rowcount or 0
            lex=self.conn.execute("DELETE FROM lexical_cache WHERE expires_at<=?",(ts,)).rowcount or 0
            return int(q+p+c+lex)
    def global_learning_stats(self,today_iso=None):
        studied=int(self.conn.execute("SELECT count(*) FROM history").fetchone()[0])
        saved=int(self.conn.execute("SELECT count(*) FROM vocab").fetchone()[0])
        sent=int(self.conn.execute("SELECT count(*) FROM deliveries WHERE status='sent'").fetchone()[0])
        q_row=self.conn.execute("SELECT count(*), coalesce(sum(correct),0) FROM quiz_results").fetchone()
        p_row=self.conn.execute("SELECT count(*), coalesce(avg(score),0) FROM pronunciation_attempts").fetchone()
        active_today=0
        if today_iso:
            active_today=int(self.conn.execute("SELECT count(DISTINCT user_id) FROM activity WHERE day=?",(today_iso,)).fetchone()[0])
        return {
            "studied":studied,
            "saved":saved,
            "sent":sent,
            "quiz_answered":int(q_row[0]),
            "quiz_correct":int(q_row[1]),
            "pron_attempts":int(p_row[0]),
            "pron_avg":round(float(p_row[1]),1),
            "active_today":active_today,
        }
