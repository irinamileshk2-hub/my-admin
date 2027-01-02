"""PostgreSQL runtime storage. SQLite is retained for legacy import and offline tests."""
import json
import os
import sqlite3
import secrets
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, time, date, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants (
 id INTEGER PRIMARY KEY, group_id INTEGER UNIQUE NOT NULL, name TEXT NOT NULL,
 token TEXT NOT NULL DEFAULT '', owner_id INTEGER NOT NULL DEFAULT 0,
 timezone TEXT NOT NULL, hours TEXT NOT NULL, faq TEXT NOT NULL DEFAULT '',
 enabled INTEGER NOT NULL DEFAULT 1, cursor TEXT, poll_gap_at TEXT, last_poll_at TEXT,
 morning_enabled INTEGER NOT NULL DEFAULT 1, morning_hour INTEGER NOT NULL DEFAULT 8,
 reminders_enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS onboarding (
 id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('pilot','test')),
 profile TEXT NOT NULL, created TEXT NOT NULL, tenant_id INTEGER UNIQUE REFERENCES tenants(id)
);
CREATE TABLE IF NOT EXISTS master_accounts (
 id INTEGER PRIMARY KEY, draft_id INTEGER UNIQUE NOT NULL REFERENCES onboarding(id),
 login TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 vk_group TEXT NOT NULL DEFAULT '', vk_profile TEXT NOT NULL DEFAULT '',
 created TEXT NOT NULL, training_step INTEGER NOT NULL DEFAULT 0,
 notification_checked INTEGER NOT NULL DEFAULT 0, trial_started TEXT
);
CREATE TABLE IF NOT EXISTS master_invites (
 id INTEGER PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('pilot','test')),
 purpose TEXT NOT NULL CHECK(purpose IN ('new','activate','reset')), label TEXT NOT NULL DEFAULT '',
 draft_id INTEGER REFERENCES onboarding(id), created TEXT NOT NULL, expires TEXT NOT NULL,
 used_at TEXT, revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS master_sessions (
 token_hash TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES master_accounts(id),
 csrf TEXT NOT NULL, expires TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pilot_leads (
 id INTEGER PRIMARY KEY, name TEXT NOT NULL, specialty TEXT NOT NULL, vk_profile TEXT NOT NULL,
 vk_group TEXT NOT NULL DEFAULT '', contact_key TEXT NOT NULL, created TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'new' CHECK(status IN ('new','contacted','closed'))
);
CREATE TABLE IF NOT EXISTS pilot_feedback (
 id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES master_accounts(id),
 kind TEXT NOT NULL CHECK(kind IN ('problem','idea','review')), body TEXT NOT NULL,
 created TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS services (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 name TEXT NOT NULL, price INTEGER NOT NULL CHECK(price>=0),
 minutes INTEGER NOT NULL CHECK(minutes BETWEEN 15 AND 720),
 active INTEGER NOT NULL DEFAULT 1, UNIQUE(tenant_id,name)
);
CREATE TABLE IF NOT EXISTS appointments (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 peer INTEGER NOT NULL, service_id INTEGER NOT NULL REFERENCES services(id),
 service_name TEXT NOT NULL, price INTEGER NOT NULL,
 start TEXT NOT NULL, "end" TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created TEXT, client_name TEXT NOT NULL DEFAULT '',
 CHECK(start<"end")
);
CREATE INDEX IF NOT EXISTS appt_window ON appointments(tenant_id,start,"end",active);
CREATE TABLE IF NOT EXISTS contacts (
 tenant_id INTEGER NOT NULL REFERENCES tenants(id), ref TEXT NOT NULL,
 name TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(tenant_id,ref)
);
CREATE TABLE IF NOT EXISTS followups (
 draft_id INTEGER NOT NULL REFERENCES onboarding(id), note TEXT NOT NULL, due TEXT NOT NULL,
 revision INTEGER NOT NULL, PRIMARY KEY(draft_id)
);
CREATE TABLE IF NOT EXISTS imports (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 created TEXT NOT NULL, kind TEXT NOT NULL, changes TEXT NOT NULL, undone TEXT
);
CREATE TABLE IF NOT EXISTS schedule_history (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 saved TEXT NOT NULL, hours TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS offers (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 service_id INTEGER NOT NULL REFERENCES services(id), amount INTEGER NOT NULL,
 first_day TEXT NOT NULL, last_day TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS waiting (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 service_id INTEGER NOT NULL REFERENCES services(id), name TEXT NOT NULL,
 contact TEXT NOT NULL, wanted TEXT NOT NULL, earliest TEXT NOT NULL, latest TEXT NOT NULL,
 closed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS blocks (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 start TEXT NOT NULL, "end" TEXT NOT NULL, CHECK(start<"end")
);
CREATE TABLE IF NOT EXISTS pending (
 tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL, nonce TEXT NOT NULL,
 action TEXT NOT NULL, expires TEXT NOT NULL, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS history (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL,
 role TEXT NOT NULL, content TEXT NOT NULL, created TEXT
);
CREATE TABLE IF NOT EXISTS handoff (
 tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS attention (
 tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL, reason TEXT NOT NULL,
 opened TEXT NOT NULL, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS inbox (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, event_key TEXT NOT NULL,
 event TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, retry_at TEXT NOT NULL DEFAULT '', last_error TEXT, received TEXT,
 UNIQUE(tenant_id,event_key)
);
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL,
 body TEXT NOT NULL, keyboard TEXT, random_id INTEGER NOT NULL,
 dedup TEXT UNIQUE, sent INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, retry_at TEXT NOT NULL DEFAULT '', last_error TEXT, queued TEXT
);
CREATE TABLE IF NOT EXISTS demo_modes (
 tenant_id INTEGER NOT NULL REFERENCES tenants(id), peer INTEGER NOT NULL,
 owner_mode INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS pilot_trace (
 tenant_id INTEGER NOT NULL REFERENCES tenants(id), event_key TEXT NOT NULL,
 peer INTEGER NOT NULL, context TEXT NOT NULL, decision TEXT, error TEXT,
 PRIMARY KEY(tenant_id,event_key)
);
CREATE TABLE IF NOT EXISTS metrics (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, created TEXT NOT NULL,
 model TEXT, input INTEGER, output INTEGER, elapsed REAL, error TEXT
);
"""

# Additive migrations keep the previous release compatible with existing data.
ADDITIONS={
    "waiting":{"matched":"INTEGER NOT NULL DEFAULT 0"},
    "blocks":{"closed_day":"TEXT"},
    "handoff":{"until_at":"TEXT"},
    "master_invites":{"lead_id":"BIGINT REFERENCES pilot_leads(id)"},
    "pilot_leads":{"draft_id":"BIGINT REFERENCES onboarding(id)"},
    "master_accounts":{"trial_started":"TEXT"},
    "history":{"created":"TEXT","reply_key":"TEXT"},
    "appointments":{"imported":"INTEGER NOT NULL DEFAULT 0","contact_ref":"TEXT","created":"TEXT","outcome":"TEXT NOT NULL DEFAULT ''","origin":"INTEGER","client_name":"TEXT NOT NULL DEFAULT ''"},
    "tenants":{"poll_gap_at":"TEXT","last_poll_at":"TEXT","morning_enabled":"INTEGER NOT NULL DEFAULT 1","morning_hour":"INTEGER NOT NULL DEFAULT 8","reminders_enabled":"INTEGER NOT NULL DEFAULT 1"},
    "inbox":{"attempts":"INTEGER NOT NULL DEFAULT 0","retry_at":"TEXT NOT NULL DEFAULT ''","last_error":"TEXT","received":"TEXT"},
    "outbox":{"vk_id":"INTEGER","attempted_at":"TEXT","last_error":"TEXT","queued":"TEXT"},
}
QUEUE_INDEXES=(
    "CREATE INDEX IF NOT EXISTS history_thread ON history(tenant_id,peer,id)",
    "CREATE INDEX IF NOT EXISTS history_reply_key ON history(reply_key)",
    "CREATE INDEX IF NOT EXISTS outbox_vk_echo ON outbox(tenant_id,peer,random_id)",
    "CREATE INDEX IF NOT EXISTS outbox_vk_id ON outbox(tenant_id,peer,vk_id)",
    "CREATE INDEX IF NOT EXISTS inbox_pending ON inbox(tenant_id,done,id)",
    "CREATE INDEX IF NOT EXISTS outbox_pending ON outbox(tenant_id,sent,id)",
    "CREATE INDEX IF NOT EXISTS outbox_peer ON outbox(tenant_id,peer,sent,id)",
    "CREATE INDEX IF NOT EXISTS history_peer ON history(tenant_id,peer,id)",
    "CREATE INDEX IF NOT EXISTS metrics_tenant ON metrics(tenant_id,id)",
    "CREATE INDEX IF NOT EXISTS history_period ON history(tenant_id,created,role)",
    "CREATE INDEX IF NOT EXISTS pilot_feedback_account ON pilot_feedback(account_id,id)",
    "CREATE INDEX IF NOT EXISTS master_session_account ON master_sessions(account_id)",
)

def utcnow():
    return datetime.now(timezone.utc)

def stamp(dt):
    if dt.tzinfo is None:
        raise ValueError("Нужен часовой пояс")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

def parse_dt(value):
    return datetime.fromisoformat(value)

class PGConnection:
    """Small shared SQL adapter; no database-specific SQL leaks into business logic."""
    def __init__(self, dsn, schema):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg import sql
        self.conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=True, connect_timeout=10, options="-c statement_timeout=15000 -c lock_timeout=10000")
        self.conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))

    def execute(self, statement, args=()):
        # psycopg interprets percent signs as parameter syntax only when parameters
        # are supplied. Preserve SQL literals (e.g. LIKE patterns/modulo).
        if not args:return self.conn.execute(statement)
        return self.conn.execute(statement.replace("%","%%").replace("?", "%s"), args)

    def commit(self): self.conn.execute("COMMIT")
    def rollback(self): self.conn.execute("ROLLBACK")
    def close(self): self.conn.close()

def visit_price(c,tid,service,day):
    offer=c.execute("""SELECT amount FROM offers WHERE tenant_id=? AND service_id=?
        AND active=1 AND first_day<=? AND last_day>=? ORDER BY id DESC LIMIT 1""",
        (tid,service["id"],day,day)).fetchone()
    return min(offer["amount"],service["price"]) if offer else service["price"]

def quoted(c,t,s,start):
    day=parse_dt(start).astimezone(ZoneInfo(t["timezone"])).date().isoformat()
    return dict(s,price=visit_price(c,t["id"],s,day))

class Store:
    def __init__(self, path, schema="public"):
        self.path = str(path)
        self.pg = self.path.startswith(("postgresql://","postgres://"))
        self.schema = schema
        if self.pg:
            # Identity columns can also accept the original IDs during migration.
            ddl = SCHEMA.replace("id INTEGER PRIMARY KEY", "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
            ddl = ddl.replace("INTEGER", "BIGINT").replace("elapsed REAL", "elapsed DOUBLE PRECISION")
            with self.tx(True) as c:
                for statement in ddl.split(";"):
                    if statement.strip(): c.execute(statement)
                for table,columns in ADDITIONS.items():
                    for col,definition in columns.items():
                        c.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {col} {definition.replace('INTEGER','BIGINT')}")
                for statement in QUEUE_INDEXES:c.execute(statement)
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            with closing(self.connect()) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.executescript(SCHEMA)
                for table,columns in ADDITIONS.items():
                    present={r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
                    for col,definition in columns.items():
                        if col not in present:c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {definition}")
                for statement in QUEUE_INDEXES:c.execute(statement)

    @classmethod
    def runtime(cls):
        dsn = os.getenv("DATABASE_URL")
        if not dsn:
            raise RuntimeError("DATABASE_URL is required for the application runtime")
        return cls(dsn)

    def connect(self):
        if self.pg: return PGConnection(self.path, self.schema)
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.create_function("lower",1,lambda v:v.casefold() if isinstance(v,str) else v)
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=15000")
        return c

    @contextmanager
    def tx(self, write=False):
        c = self.connect()
        try:
            c.execute("BEGIN" if self.pg or not write else "BEGIN IMMEDIATE")
            if self.pg and write:
                # Database-level lock across all application processes; external API calls
                # are not executed under the lock. Scoped to this schema/database.
                c.execute("SELECT pg_advisory_xact_lock(hashtext(?))", ("my-admin:"+self.schema,))
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def rows(self, sql, args=()):
        with self.tx() as c:
            return [dict(r) for r in c.execute(sql,args)]

    def search_history(self, tid, query="", limit=60):
        query=query.strip()[:200]
        if not query:
            return self.rows("SELECT id,peer,role,content FROM history WHERE tenant_id=? ORDER BY id DESC LIMIT ?",(tid,limit))
        # Escape LIKE metacharacters with !; the value is always parameterized.
        pattern="%"+query.replace("!","!!").replace("%","!%").replace("_","!_")+"%"
        return self.rows("""SELECT id,peer,role,content FROM history WHERE tenant_id=?
            AND (lower(content) LIKE lower(?) ESCAPE '!' OR CAST(peer AS TEXT) LIKE ? ESCAPE '!')
            ORDER BY id DESC LIMIT ?""",(tid,pattern,pattern,limit))

    def tenant(self, tid):
        rows = self.rows("SELECT * FROM tenants WHERE id=?", (tid,))
        if not rows: raise ValueError("Клиент не найден")
        return rows[0]

    def create(self, group_id, name, token="", owner_id=0, tz="Asia/Krasnoyarsk",
               hours=None, faq=""):
        ZoneInfo(tz)
        hours = hours if hours is not None else {str(i):["10:00","19:00"] for i in range(5)}
        validate_hours(hours)
        if int(group_id)<=0 or not name.strip(): raise ValueError("Укажите группу и название")
        with self.tx(True) as c:
            return c.execute("""INSERT INTO tenants(group_id,name,token,owner_id,timezone,hours,faq)
              VALUES(?,?,?,?,?,?,?) RETURNING id""",(group_id,name,token,owner_id,tz,json.dumps(hours),faq)).fetchone()["id"]

    def service(self, tid, name, price, minutes):
        if not name.strip(): raise ValueError("Название услуги обязательно")
        with self.tx(True) as c:
            c.execute("""INSERT INTO services(tenant_id,name,price,minutes) VALUES(?,?,?,?)
              ON CONFLICT(tenant_id,name) DO UPDATE SET price=excluded.price,minutes=excluded.minutes,active=1""",
              (tid,name.strip(),price,minutes))

    def services(self, tid):
        return self.rows("SELECT id,name,price,minutes FROM services WHERE tenant_id=? AND active=1 ORDER BY id",(tid,))

    def available(self, tid, service_id, day, *, now=None):
        with self.tx() as c:
            t = c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone()
            s = c.execute("SELECT * FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,service_id)).fetchone()
            if not s: raise ValueError("Услуга не найдена")
            tz = ZoneInfo(t["timezone"])
            day = date.fromisoformat(day)
            present = now or utcnow()
            if day < present.astimezone(tz).date() or day > present.astimezone(tz).date()+timedelta(days=60):
                return []
            result=[]
            for start,stop in work_windows(t,day):
                while start+timedelta(minutes=s["minutes"])<=stop:
                    end=start+timedelta(minutes=s["minutes"])
                    if start >= present and not collision(c,tid,start,end):
                        result.append(start.isoformat(timespec="minutes"))
                    start += timedelta(minutes=30)
            return result

    def propose(self, c, tid, peer, action):
        nonce=secrets.token_urlsafe(15)
        c.execute("""INSERT INTO pending VALUES(?,?,?,?,?) ON CONFLICT(tenant_id,peer)
            DO UPDATE SET nonce=excluded.nonce,action=excluded.action,expires=excluded.expires""",
            (tid,peer,nonce,json.dumps(action,ensure_ascii=False),stamp(utcnow()+timedelta(minutes=30))))
        return nonce

    def confirm(self,c,tid,peer,nonce,owner=False):
        p=c.execute("SELECT * FROM pending WHERE tenant_id=? AND peer=?",(tid,peer)).fetchone()
        if not p or not secrets.compare_digest(p["nonce"],nonce) or p["expires"]<stamp(utcnow()):
            return "Подтверждение устарело. Пожалуйста, выберите действие заново.",False
        c.execute("DELETE FROM pending WHERE tenant_id=? AND peer=?",(tid,peer))
        a=json.loads(p["action"]); kind=a["kind"]
        t=c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone()
        if not t or not t["enabled"]: return "Запись временно недоступна.",False
        if owner and (not t["owner_id"] or peer!=t["owner_id"]): return "Нет доступа.",False
        if kind=="book_many":
            items=a.get("items",[])
            if not 2<=len(items)<=5:return "Некорректный набор записей.",False
            checked=[]
            for item in items:
                s=c.execute("SELECT * FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,item["service_id"])).fetchone()
                if s:s=quoted(c,t,s,item["start"])
                if not s or s["price"]!=item["price"] or s["minutes"]!=item["minutes"]:
                    return "Условия услуги изменились. Ни одна запись не создана.",False
                start=parse_dt(item["start"]);end=start+timedelta(minutes=s["minutes"])
                if (not valid_window(t,start,end) or collision(c,tid,start,end)
                        or any(start<e and end>b for _,b,e in checked)):
                    return "Одно из выбранных времён недоступно. Ни одна запись не создана.",False
                checked.append((s,start,end))
            for s,start,end in checked:
                c.execute("""INSERT INTO appointments(tenant_id,peer,service_id,service_name,price,start,"end",created)
                    VALUES(?,?,?,?,?,?,?,?)""",(tid,peer,s["id"],s["name"],s["price"],stamp(start),stamp(end),stamp(utcnow())))
            return "Вы записаны:\n"+"\n".join(f'{s["name"]}, {local_label(t,start)}, {s["price"]} ₽' for s,start,end in checked),True
        if kind in ("book","move"):
            s=c.execute("SELECT * FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,a["service_id"])).fetchone()
            if s and kind=="book":s=quoted(c,t,s,a["start"])
            if not s or s["price"]!=a["price"] or s["minutes"]!=a["minutes"]:
                return "Условия услуги изменились. Пожалуйста, выберите время заново.",False
            start=parse_dt(a["start"]); end=start+timedelta(minutes=s["minutes"])
            old=None
            if kind=="move":
                old=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND peer=? AND id=? AND active=1",(tid,peer,a["booking_id"])).fetchone()
                if not old or old["start"]<=stamp(utcnow()) or old["service_id"]!=s["id"]: return "Запись не найдена.",False
                end=start+(parse_dt(old["end"])-parse_dt(old["start"]))
            if not valid_window(t,start,end) or collision(c,tid,start,end,old["id"] if old else -1):
                return "Это время уже недоступно. Давайте выберем другое.",False
            if old:
                c.execute("UPDATE appointments SET active=0,outcome='moved' WHERE id=?",(old["id"],))
            price=old["price"] if old else s["price"]
            c.execute("""INSERT INTO appointments(tenant_id,peer,service_id,service_name,price,start,"end",created,client_name)
                VALUES(?,?,?,?,?,?,?,?,?)""",(tid,peer,s["id"],old["service_name"] if old else s["name"],price,stamp(start),stamp(end),stamp(utcnow()),old["client_name"] if old else ""))
            label="Запись перенесена" if old else "Вы записаны"
            return f'{label}: {old["service_name"] if old else s["name"]}, {local_label(t,start)}, {price} ₽.',True
        if kind=="cancel":
            row=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND peer=? AND id=? AND active=1 AND start>?",
                          (tid,peer,a["booking_id"],stamp(utcnow()))).fetchone()
            if not row: return "Запись не найдена или уже прошла.",False
            c.execute("UPDATE appointments SET active=0,outcome='cancelled' WHERE id=?",(row["id"],))
            return f'Запись отменена: {row["service_name"]}, {local_label(t,parse_dt(row["start"]))}.',True
        if kind=="block" and owner:
            start,end=parse_dt(a["start"]),parse_dt(a["end"])
            if start<utcnow() or end<=start or collision(c,tid,start,end):
                return "Не могу закрыть это время: оно уже занято, прошло или указано неверно.",False
            c.execute('INSERT INTO blocks(tenant_id,start,"end") VALUES(?,?,?)',(tid,stamp(start),stamp(end)))
            return f"Время закрыто: {local_label(t,start)} — {local_label(t,end)}.",True
        if kind=="price" and owner:
            result=c.execute("UPDATE services SET price=? WHERE tenant_id=? AND id=? AND active=1",
                             (a["price"],tid,a["service_id"]))
            return ("Цена изменена. Существующие записи сохраняют прежнюю цену.",True) if result.rowcount else ("Услуга не найдена.",False)
        return "Действие недоступно.",False

    def enqueue(self,c,tid,peer,body,keyboard=None,dedup=None):
        if not peer: return
        c.execute("""INSERT INTO outbox(tenant_id,peer,body,keyboard,random_id,dedup,queued)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT(dedup) DO NOTHING""",(tid,peer,body,json.dumps(keyboard,ensure_ascii=False) if keyboard else None,
                                     secrets.randbelow(2**31-1)+1,dedup,stamp(utcnow())))

    def record(self,c,tid,peer,role,content,reply_key=None):
        c.execute("INSERT INTO history(tenant_id,peer,role,content,created,reply_key) VALUES(?,?,?,?,?,?)",(tid,peer,role,content,stamp(utcnow()),reply_key))

def minute_of_day(value):
    if value=="24:00":return 1440
    t=time.fromisoformat(value)
    if t.second or t.microsecond or t.tzinfo:raise ValueError("Неверное время")
    return t.hour*60+t.minute

def hour_label(minute):
    return f"{minute//60:02}:{minute%60:02}"

def intervals_for(hours,day):
    raw=hours.get(str(day),[])
    if not raw:return []
    # Existing installations stored a single pair; support both representations.
    return [raw] if isinstance(raw[0],str) else raw

def validate_hours(hours):
    if not isinstance(hours,dict):raise ValueError("Расписание должно быть объектом")
    for day in hours:
        if day not in [str(i) for i in range(7)]:raise ValueError("Неверный день")
        raw=hours[day]
        if not isinstance(raw,list):raise ValueError("Неверный интервал")
        previous=-1
        for pair in intervals_for(hours,day):
            if not isinstance(pair,list) or len(pair)!=2:raise ValueError("Неверный интервал")
            a,b=map(minute_of_day,pair)
            if not 0<=a<b<=1440 or a<previous:raise ValueError("Интервалы пересекаются")
            previous=b

def work_windows(t,day):
    tz=ZoneInfo(t["timezone"])
    midnight=datetime.combine(day,time.min,tz)
    return [(midnight+timedelta(minutes=minute_of_day(a)),midnight+timedelta(minutes=minute_of_day(b)))
            for a,b in intervals_for(json.loads(t["hours"]),day.weekday())]

def valid_window(t,start,end):
    if start.tzinfo is None or end<=start or start<utcnow():return False
    local=start.astimezone(ZoneInfo(t["timezone"]))
    if local.date()>utcnow().astimezone(local.tzinfo).date()+timedelta(days=60):return False
    return any(a<=start and end<=b and (start-a).total_seconds()%1800==0 for a,b in work_windows(t,local.date()))

def collision(c,tid,start,end,ignore=-1):
    a,b=stamp(start),stamp(end)
    return bool(c.execute("""SELECT 1 FROM appointments WHERE tenant_id=? AND active=1 AND id!=?
        AND start<? AND "end">? UNION ALL SELECT 1 FROM blocks WHERE tenant_id=? AND start<? AND "end">? LIMIT 1""",
        (tid,ignore,b,a,tid,b,a)).fetchone())

def local_label(t,dt):
    return dt.astimezone(ZoneInfo(t["timezone"])).strftime("%d.%m.%Y в %H:%M")
