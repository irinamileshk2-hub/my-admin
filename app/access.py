"""Invite-only accounts, scoped sessions and credential management. No paid or external calls."""
import hashlib
import hmac
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from urllib.parse import urlsplit

from .store import utcnow, stamp

COOKIE="myadmin_master"
FORM_COOKIE="myadmin_form"
SESSION_DAYS=30
TOKEN_RE=re.compile(r"[A-Za-z0-9_-]{43}")
KDF_SLOTS=threading.BoundedSemaphore(4)

@dataclass(frozen=True)
class Access:
    csrf: str
    account: dict|None=None

    @property
    def master(self):return self.account is not None

def secret():return secrets.token_urlsafe(32)

def digest(value):return hashlib.sha256(value.encode("utf-8")).hexdigest()

def public_base(value):
    if not value:return ""
    u=urlsplit(value)
    if u.scheme!="https" or not u.hostname or u.username or u.password or u.path not in ("","/") or u.query or u.fragment:
        raise ValueError("Укажите HTTPS-адрес без пути, например https://admin.example.ru")
    if not re.fullmatch(r"[A-Za-z0-9.-]+",u.hostname) or not "." in u.hostname:raise ValueError("Нужен публичный адрес")
    return value.rstrip("/")

def password_hash(password):
    if not isinstance(password,str) or not 10<=len(password)<=128 or len(password.encode())>512:
        raise ValueError("Пароль должен содержать от 10 до 128 символов")
    salt=secrets.token_bytes(16)
    with KDF_SLOTS:
        hashed=hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1,dklen=32)
    return salt.hex()+":"+hashed.hex()

def verify(password,saved):
    if not isinstance(password,str) or not 10<=len(password)<=128 or len(password.encode())>512:return False
    try:
        salt,expected=map(bytes.fromhex,saved.split(":"))
        with KDF_SLOTS:
            result=hashlib.scrypt(password.encode(),salt=salt,n=16384,r=8,p=1,dklen=32)
        return hmac.compare_digest(result,expected)
    except (ValueError,TypeError):return False

# Fixed dummy verifier (same cost as real account) prevents cheap username enumeration.
DUMMY="00"*16+":"+"00"*32

def invite(db,kind="pilot",label="",draft_id=None,purpose="new",lead_id=None):
    if kind not in ("pilot","test") or purpose not in ("new","activate","reset") or len(label)>160:
        raise ValueError("Неверные параметры приглашения")
    raw=secret()
    with db.tx(True) as c:
        if lead_id is not None:
            lead=c.execute("SELECT * FROM pilot_leads WHERE id=? AND status<>'closed'",(lead_id,)).fetchone()
            if not lead or purpose!="new" or draft_id is not None:raise ValueError("Заявка недоступна")
            kind,label,draft_id="pilot",lead["name"],lead["draft_id"]
            purpose="activate" if draft_id else "new"
            c.execute("UPDATE master_invites SET revoked=1 WHERE lead_id=? AND used_at IS NULL",(lead_id,))
        if purpose!="new":
            draft=c.execute("SELECT kind FROM onboarding WHERE id=?",(draft_id,)).fetchone()
            if not draft:raise ValueError("Анкета не найдена")
            kind=draft["kind"]
            account=c.execute("SELECT id FROM master_accounts WHERE draft_id=?",(draft_id,)).fetchone()
            if (purpose=="activate" and account) or (purpose=="reset" and not account):raise ValueError("Проверьте состояние кабинета")
            # Only the latest account recovery or activation link is usable.
            c.execute("UPDATE master_invites SET revoked=1 WHERE draft_id=? AND used_at IS NULL",(draft_id,))
        elif draft_id is not None:raise ValueError("Неверное приглашение")
        c.execute("""INSERT INTO master_invites(token_hash,kind,purpose,label,draft_id,created,expires,lead_id)
            VALUES(?,?,?,?,?,?,?,?)""",(digest(raw),kind,purpose,label.strip(),draft_id,stamp(utcnow()),
                                     stamp(utcnow()+timedelta(days=2 if purpose=="reset" else 14)),lead_id))
    return raw

def valid_invite(c,raw):
    if not TOKEN_RE.fullmatch(raw):return None
    return c.execute("SELECT * FROM master_invites WHERE token_hash=? AND revoked=0 AND used_at IS NULL AND expires>?",(digest(raw),stamp(utcnow()))).fetchone()

def inspect_invite(db,raw):
    with db.tx() as c:
        r=valid_invite(c,raw)
        return dict(r) if r else None

def validate_vk(value,required=False):
    value=value.strip()
    if not value and not required:return ""
    if value.startswith("@"):value=value[1:]
    if re.match(r"^(?:https?://)?(?:www\.|m\.)?vk\.(?:ru|com)/",value,re.I):
        value=re.split(r"[?#]",value,1)[0]
        value=re.sub(r"^(?:https?://)?(?:www\.|m\.)?vk\.(ru|com)/",lambda m:"https://vk."+m[1].lower()+"/",value,flags=re.I)
    if not re.fullmatch(r"(?:(?:https?://)?(?:www\.)?vk\.(?:ru|com)/)?[A-Za-z0-9_.-]{1,100}/?",value):
        raise ValueError("Укажите ссылку VK или числовой ID без дополнительных параметров")
    return value

def redeem(db,raw,password,profile=None,vk_group="",vk_profile=""):
    # Validate password outside the DB write lock. Re-read invitation in the transaction.
    hashed=password_hash(password)
    with db.tx(True) as c:
        inv=valid_invite(c,raw)
        if not inv:raise ValueError("Ссылка недействительна или уже использована")
        draft_id=inv["draft_id"]
        lead=None
        if inv["lead_id"]:
            lead=c.execute("SELECT * FROM pilot_leads WHERE id=? AND status<>'closed'",(inv["lead_id"],)).fetchone()
            if not lead or lead["draft_id"]!=draft_id:raise ValueError("Запросите новую ссылку у администратора")
        elif draft_id and inv["purpose"]=="activate":
            lead=c.execute("SELECT * FROM pilot_leads WHERE draft_id=? AND status<>'closed'",(draft_id,)).fetchone()
        if inv["purpose"]=="new":
            if profile is None:raise ValueError("Заполните анкету")
            group=validate_vk(vk_group)
            owner=validate_vk(vk_profile,True)
            draft_id=c.execute("INSERT INTO onboarding(kind,profile,created) VALUES(?,?,?) RETURNING id",
                (inv["kind"],profile.model_dump_json(),stamp(utcnow()))).fetchone()["id"]
        elif inv["purpose"]=="activate":
            group=lead["vk_group"] if lead else validate_vk(vk_group)
            owner=lead["vk_profile"] if lead else validate_vk(vk_profile)
        else:group=owner=""
        if inv["purpose"]=="reset":
            account=c.execute("SELECT id FROM master_accounts WHERE draft_id=?",(draft_id,)).fetchone()
            if not account:raise ValueError("Кабинет не найден")
            aid=account["id"]
            c.execute("UPDATE master_accounts SET password_hash=?,active=1 WHERE id=?",(hashed,aid))
            c.execute("DELETE FROM master_sessions WHERE account_id=?",(aid,))
        else:
            if c.execute("SELECT 1 FROM master_accounts WHERE draft_id=?",(draft_id,)).fetchone():raise ValueError("Кабинет уже создан")
            login="master-"+secrets.token_hex(5)
            aid=c.execute("""INSERT INTO master_accounts(draft_id,login,password_hash,vk_group,vk_profile,created)
                VALUES(?,?,?,?,?,?) RETURNING id""",(draft_id,login,hashed,group,owner,stamp(utcnow()))).fetchone()["id"]
        if lead:
            c.execute("UPDATE pilot_leads SET draft_id=?,status='contacted',vk_profile=?,vk_group=? WHERE id=?",
                      (draft_id,owner,group,lead["id"]))
        c.execute("UPDATE master_invites SET used_at=?,draft_id=? WHERE id=?",(stamp(utcnow()),draft_id,inv["id"]))
        session=new_session(c,aid)
    return session

def new_session(c,aid):
    raw=secret()
    c.execute("DELETE FROM master_sessions WHERE expires<=?",(stamp(utcnow()),))
    c.execute("INSERT INTO master_sessions(token_hash,account_id,csrf,expires) VALUES(?,?,?,?)",
        (digest(raw),aid,secret(),stamp(utcnow()+timedelta(days=SESSION_DAYS))))
    return raw

def login(db,name,password):
    name=name.strip().casefold()
    rows=db.rows("SELECT id,password_hash,active FROM master_accounts WHERE login=?",(name[:64],))
    account=rows[0] if rows else None
    ok=verify(password,account["password_hash"] if account else DUMMY)
    if not ok or not account or not account["active"]:return None
    with db.tx(True) as c:
        current=c.execute("SELECT password_hash,active FROM master_accounts WHERE id=?",(account["id"],)).fetchone()
        if not current or not current["active"] or current["password_hash"]!=account["password_hash"]:return None
        return new_session(c,account["id"])

def session(db,raw):
    if not raw or not TOKEN_RE.fullmatch(raw):return None
    rows=db.rows("""SELECT a.id,a.draft_id,a.login,a.training_step,a.notification_checked,a.trial_started,a.vk_group,a.vk_profile,
      o.tenant_id,o.kind,o.profile,s.csrf FROM master_sessions s
      JOIN master_accounts a ON a.id=s.account_id JOIN onboarding o ON o.id=a.draft_id
      WHERE s.token_hash=? AND s.expires>? AND a.active=1""",(digest(raw),stamp(utcnow())))
    return rows[0] if rows else None

def logout(db,raw):
    if raw and TOKEN_RE.fullmatch(raw):
        with db.tx(True) as c:c.execute("DELETE FROM master_sessions WHERE token_hash=?",(digest(raw),))

def disable(db,did):
    with db.tx(True) as c:
        c.execute("UPDATE master_accounts SET active=0 WHERE draft_id=?",(did,))
        c.execute("DELETE FROM master_sessions WHERE account_id IN (SELECT id FROM master_accounts WHERE draft_id=?)",(did,))
        c.execute("UPDATE master_invites SET revoked=1 WHERE draft_id=? AND used_at IS NULL",(did,))

class RateLimit:
    """Small per-process limiter for credential endpoints, not normal bot traffic."""
    def __init__(self):self.lock=threading.Lock();self.buckets={}
    def allow(self,key):
        now=time.monotonic()
        with self.lock:
            self.buckets={k:v for k,v in self.buckets.items() if v[0]>now}
            if len(self.buckets)>=1000 and key not in self.buckets:return False
            until,count=self.buckets.get(key,(now+60,0))
            if count>=15:return False
            self.buckets[key]=(until,count+1)
            return True
