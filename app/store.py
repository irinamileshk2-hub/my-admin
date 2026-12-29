"""Single-instance pilot storage. All booking mutations serialize in SQLite."""
import json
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
 enabled INTEGER NOT NULL DEFAULT 1, cursor TEXT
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
 start TEXT NOT NULL, end TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
 CHECK(start<end)
);
CREATE INDEX IF NOT EXISTS appt_window ON appointments(tenant_id,start,end,active);
CREATE TABLE IF NOT EXISTS blocks (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL REFERENCES tenants(id),
 start TEXT NOT NULL, end TEXT NOT NULL, CHECK(start<end)
);
CREATE TABLE IF NOT EXISTS pending (
 tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL, nonce TEXT NOT NULL,
 action TEXT NOT NULL, expires TEXT NOT NULL, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS history (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL,
 role TEXT NOT NULL, content TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS handoff (
 tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL, PRIMARY KEY(tenant_id,peer)
);
CREATE TABLE IF NOT EXISTS inbox (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, event_key TEXT NOT NULL,
 event TEXT NOT NULL, done INTEGER NOT NULL DEFAULT 0, UNIQUE(tenant_id,event_key)
);
CREATE TABLE IF NOT EXISTS outbox (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, peer INTEGER NOT NULL,
 body TEXT NOT NULL, keyboard TEXT, random_id INTEGER NOT NULL,
 dedup TEXT UNIQUE, sent INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, retry_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS metrics (
 id INTEGER PRIMARY KEY, tenant_id INTEGER NOT NULL, created TEXT NOT NULL,
 model TEXT, input INTEGER, output INTEGER, elapsed REAL, error TEXT
);
"""

def utcnow():
    return datetime.now(timezone.utc)

def stamp(dt):
    if dt.tzinfo is None:
        raise ValueError("Нужен часовой пояс")
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")

def parse_dt(value):
    return datetime.fromisoformat(value)

class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def connect(self):
        c = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA busy_timeout=15000")
        return c

    @contextmanager
    def tx(self, write=False):
        c = self.connect()
        try:
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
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
              VALUES(?,?,?,?,?,?,?)""",(group_id,name,token,owner_id,tz,json.dumps(hours),faq)).lastrowid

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
            bounds = work_window(t,day)
            if not bounds: return []
            start, stop = bounds
            result=[]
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
        if kind in ("book","move"):
            s=c.execute("SELECT * FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,a["service_id"])).fetchone()
            if not s or s["price"]!=a["price"] or s["minutes"]!=a["minutes"]:
                return "Условия услуги изменились. Пожалуйста, выберите время заново.",False
            start=parse_dt(a["start"]); end=start+timedelta(minutes=s["minutes"])
            old=None
            if kind=="move":
                old=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND peer=? AND id=? AND active=1",(tid,peer,a["booking_id"])).fetchone()
                if not old or old["start"]<=stamp(utcnow()) or old["service_id"]!=s["id"]: return "Запись не найдена.",False
            if not valid_window(t,start,end) or collision(c,tid,start,end,old["id"] if old else -1):
                return "Это время уже недоступно. Давайте выберем другое.",False
            if old:
                c.execute("UPDATE appointments SET active=0 WHERE id=?",(old["id"],))
            price=old["price"] if old else s["price"]
            c.execute("""INSERT INTO appointments(tenant_id,peer,service_id,service_name,price,start,end)
                VALUES(?,?,?,?,?,?,?)""",(tid,peer,s["id"],s["name"],price,stamp(start),stamp(end)))
            label="Запись перенесена" if old else "Вы записаны"
            return f'{label}: {s["name"]}, {local_label(t,start)}, {price} ₽.',True
        if kind=="cancel":
            row=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND peer=? AND id=? AND active=1 AND start>?",
                          (tid,peer,a["booking_id"],stamp(utcnow()))).fetchone()
            if not row: return "Запись не найдена или уже прошла.",False
            c.execute("UPDATE appointments SET active=0 WHERE id=?",(row["id"],))
            return f'Запись отменена: {row["service_name"]}, {local_label(t,parse_dt(row["start"]))}.',True
        if kind=="block" and owner:
            start,end=parse_dt(a["start"]),parse_dt(a["end"])
            if start<utcnow() or end<=start or collision(c,tid,start,end):
                return "Не могу закрыть это время: оно уже занято, прошло или указано неверно.",False
            c.execute("INSERT INTO blocks(tenant_id,start,end) VALUES(?,?,?)",(tid,stamp(start),stamp(end)))
            return f"Время закрыто: {local_label(t,start)} — {local_label(t,end)}.",True
        if kind=="price" and owner:
            result=c.execute("UPDATE services SET price=? WHERE tenant_id=? AND id=? AND active=1",
                             (a["price"],tid,a["service_id"]))
            return ("Цена изменена. Существующие записи сохраняют прежнюю цену.",True) if result.rowcount else ("Услуга не найдена.",False)
        return "Действие недоступно.",False

    def enqueue(self,c,tid,peer,body,keyboard=None,dedup=None):
        if not peer: return
        c.execute("""INSERT OR IGNORE INTO outbox(tenant_id,peer,body,keyboard,random_id,dedup)
            VALUES(?,?,?,?,?,?)""",(tid,peer,body,json.dumps(keyboard,ensure_ascii=False) if keyboard else None,
                                     secrets.randbelow(2**31-1)+1,dedup))

    def record(self,c,tid,peer,role,content):
        c.execute("INSERT INTO history(tenant_id,peer,role,content) VALUES(?,?,?,?)",(tid,peer,role,content))

def validate_hours(hours):
    if not isinstance(hours,dict): raise ValueError("Расписание должно быть объектом")
    for day,pair in hours.items():
        if day not in [str(i) for i in range(7)] or len(pair)!=2 or time.fromisoformat(pair[0])>=time.fromisoformat(pair[1]):
            raise ValueError("Неверный рабочий интервал")

def work_window(t,day):
    pair=json.loads(t["hours"]).get(str(day.weekday()))
    if not pair:return None
    tz=ZoneInfo(t["timezone"])
    return tuple(datetime.combine(day,time.fromisoformat(x),tz) for x in pair)

def valid_window(t,start,end):
    if start.tzinfo is None or end<=start or start<utcnow(): return False
    local=start.astimezone(ZoneInfo(t["timezone"]))
    if local.date()>utcnow().astimezone(local.tzinfo).date()+timedelta(days=60): return False
    bounds=work_window(t,local.date())
    return bool(bounds and bounds[0]<=start and end<=bounds[1] and (start-bounds[0]).total_seconds()%1800==0)

def collision(c,tid,start,end,ignore=-1):
    a,b=stamp(start),stamp(end)
    return bool(c.execute("""SELECT 1 FROM appointments WHERE tenant_id=? AND active=1 AND id!=?
        AND start<? AND end>? UNION ALL SELECT 1 FROM blocks WHERE tenant_id=? AND start<? AND end>? LIMIT 1""",
        (tid,ignore,b,a,tid,b,a)).fetchone())

def local_label(t,dt):
    return dt.astimezone(ZoneInfo(t["timezone"])).strftime("%d.%m.%Y в %H:%M")
