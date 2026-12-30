"""Public trials. Each has a disposable calendar, no production store or VK worker."""
from datetime import datetime, timedelta
import os
import secrets
from tempfile import TemporaryDirectory
from threading import Lock, Timer
from typing import Literal
from zoneinfo import ZoneInfo
from fastapi import HTTPException
from pydantic import BaseModel, Field
from .agent import Agent, Decision
from .onboarding import Profile
from .store import Store, parse_dt, utcnow


class Step(BaseModel):
    key: str = Field(min_length=30, max_length=64)
    role: Literal["client","master"] = "client"
    kind: Literal["view","book","move","cancel","schedule","price","block","confirm","chat"]
    service_id: int = Field(default=1, ge=1, le=10)
    booking_id: int | None = Field(default=None, ge=1, le=10000)
    offset: int = Field(default=1, ge=1, le=7)
    clock: str = Field(default="10:00", pattern=r"^([01]\d|2[0-3]):[03]0$")
    price: int | None = Field(default=None, ge=0, le=10000000)
    text: str = Field(default="", max_length=500)
    confirm: str = Field(default="", max_length=64)


class Trial:
    def __init__(self, profile):
        self.folder = TemporaryDirectory(prefix="trial-")
        self.db = Store(self.folder.name+"/trial.sqlite")
        self.tz = ZoneInfo(profile.timezone)
        self.today = utcnow().astimezone(self.tz).date()
        self.tid = self.db.create(123456789, profile.name, owner_id=22, tz=profile.timezone,
                                  hours=profile.hours, faq=profile.faq())
        for s in profile.services:
            self.db.service(self.tid,s.name,s.price,s.minutes)
        self.lock = Lock()
        self.steps = 0
        self.ai = Agent(self.db)

    def state(self, sid, offset):
        day = (self.today+timedelta(days=offset)).isoformat()
        slots = [v[11:16] for v in self.db.available(self.tid,sid,day)]
        items = self.db.rows('SELECT id,service_id,service_name,start,"end" FROM appointments WHERE active=1 ORDER BY start')
        blocks = self.db.rows('SELECT start,"end" FROM blocks')
        for item in items+blocks:
            for field in ("start","end"):
                item[field] = parse_dt(item[field]).astimezone(self.tz).isoformat(timespec="minutes")
        return dict(day=day,offset=offset,slots=slots,services=self.db.services(self.tid),
                    items=items,blocks=blocks,pending={str(x["peer"]):x["nonce"] for x in
                    self.db.rows("SELECT peer,nonce FROM pending")})

    def run(self, step, reserve):
        services = self.db.services(self.tid)
        if step.service_id > len(services):
            raise HTTPException(422,"Выберите услугу")
        if step.kind=="view":
            return self.state(step.service_id,step.offset)
        master = step.role=="master"
        k = step.kind
        if k not in ("chat","confirm") and master != (k in ("block","schedule","price")):
            raise HTTPException(403,"Смените роль")
        day = self.today+timedelta(days=step.offset)
        start = datetime.fromisoformat(f"{day}T{step.clock}").replace(tzinfo=self.tz)
        name = services[step.service_id-1]["name"]
        text = {"book":f"Запишите на {day:%d.%m} в {step.clock} — {name}",
                "move":f"Перенесите на {day:%d.%m} в {step.clock}",
                "cancel":"Отмените запись", "confirm":"Подтверждаю",
                "schedule":"Покажи мои записи", "block":f"Закрой час с {step.clock} на {day:%d.%m}",
                "price":f"{name} — новая цена {step.price} ₽", "chat":step.text.strip()}[k]
        if not text or (k=="confirm" and not step.confirm) or (k=="price" and step.price is None):
            raise HTTPException(422,"Заполните поле")
        payload = None
        if k=="chat":
            reserve()
            agent = self.ai
        else:
            if k=="confirm":
                payload={"confirm":step.confirm}
            agent = Agent(self.db,lambda *_:Decision(kind=k,service_id=step.service_id,
                booking_id=step.booking_id,start=start.isoformat(),end=(start+timedelta(hours=1)).isoformat(),
                price=step.price))
        last = self.db.rows("SELECT coalesce(max(id),0) AS n FROM outbox")[0]["n"]
        agent.process(self.tid,22 if master else 11,text,secrets.token_hex(12),payload,master)
        messages = self.db.rows("SELECT peer,body FROM outbox WHERE id>? ORDER BY id",(last,))
        for m in messages:
            m["body"]=m["body"].split("\nОткрыть диалог:")[0]
        return dict(self.state(step.service_id,step.offset),messages=messages,text=text)


def install(app):
    trials = {}
    guard = Lock()
    limit = int(os.getenv("DEMO_AI_DAILY") or 0) if os.getenv("LLM_API_KEY") else 0
    usage = [None,0]

    def reserve():
        with guard:
            today = utcnow().date()
            if usage[0]!=today:
                usage[:] = [today,0]
            if usage[1]>=limit:
                raise HTTPException(429,"Свободный чат недоступен. Кнопки работают без ИИ.")
            usage[1]+=1

    def expire(key):
        with guard:
            trial = trials.pop(key,None)
        if trial:
            with trial.lock:
                trial.folder.cleanup()

    @app.post("/demo/start")
    def start(profile:Profile):
        if len(profile.services)>10:
            raise HTTPException(422,"До 10 услуг")
        key = secrets.token_urlsafe(32)
        with guard:
            if len(trials)>=80:
                raise HTTPException(429,"Все демо заняты. Попробуйте позже.")
            trial = Trial(profile)
            trials[key] = trial
        timer=Timer(1800,expire,(key,))
        timer.daemon=True
        timer.start()
        for offset in range(1,8):
            result = trial.state(1,offset)
            if result["slots"]:break
        return dict(result,key=key,ai=limit>0)

    @app.post("/demo/action")
    def action(step:Step):
        with guard:
            trial = trials.get(step.key)
            if not trial or trial.steps>=200:
                raise HTTPException(410,"Запустите пример заново")
            if not trial.lock.acquire(False):
                raise HTTPException(409,"Дождитесь ответа")
            trial.steps+=1
        try:
            return trial.run(step,reserve)
        finally:
            trial.lock.release()
