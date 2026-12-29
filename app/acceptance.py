"""End-to-end synthetic VK input, real model and database, no external VK sends."""
import json
import os
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .agent import Agent, Model
from .store import Store, utcnow, stamp
from .vk import receive, drain_inbox
from .reporter import publish, ISSUE, safe_error

RESULT_ISSUE=ISSUE.rsplit("/",1)[0]+"/3"
TZ=ZoneInfo("Asia/Krasnoyarsk")

class Scenario:
    def __init__(self,db,index,name,model_factory):
        self.db=db; self.name=name; self.steps=[]; self.checks=[]; self.calls=[]; self.event=0
        self.tid=db.create(900000+index,"Тестовая студия",owner_id=900,hours={str(i):["09:00","20:00"] for i in range(7)})
        for service,price,minutes in [("Наращивание ногтей",2500,120),("Педикюр",2200,90),("Маникюр",1200,60)]:
            db.service(self.tid,service,price,minutes)
        self.services={r["name"]:r for r in db.services(self.tid)}
        self.day=(utcnow().astimezone(TZ).date()+timedelta(days=1)).isoformat()
        model=model_factory(db)
        def record(tid,ctx):
            try:
                result=model(tid,ctx);self.calls.append(result.model_dump());return result
            except Exception as exc:
                self.calls.append({"error":type(exc).__name__});raise
        self.agent=Agent(db,record)

    def send(self,text,peer=101,payload=None):
        self.event+=1;key=f"accept-{self.tid}-{self.event}"
        msg={"from_id":peer,"peer_id":peer,"text":text}
        if payload:msg["payload"]=payload
        event={"type":"message_new","event_id":key,"object":{"message":msg}}
        t=self.db.tenant(self.tid)
        receive(self.db,t,[event],str(self.event));drain_inbox(self.db,self.agent,t)
        rows=self.db.rows("SELECT body,keyboard FROM outbox WHERE tenant_id=? AND dedup IN (?,?) ORDER BY id",
                          (self.tid,f"reply:{self.tid}:{key}",f"owner:{self.tid}:{key}"))
        self.steps.append({"message":text,"role":"owner" if peer==900 else "client","responses":[r["body"] for r in rows],
                           "decision":self.calls[-1] if len(self.calls)>sum(1 for s in self.steps if s["decision"] is not None) else None})
        self.last_keyboard=next((r["keyboard"] for r in rows if r["keyboard"]),None)
        return " ".join(r["body"] for r in rows)

    def check(self,label,condition):
        self.checks.append({"criterion":label,"ok":bool(condition)})

    def confirm(self,peer=101):
        if not getattr(self,"last_keyboard",None):
            self.check("Предложение содержит кнопку подтверждения",False);return ""
        payload=json.loads(self.last_keyboard)["buttons"][0][0]["action"]["payload"]
        self.check("Предложение содержит кнопку подтверждения",True)
        return self.send("Подтвердить",peer,payload)

    def active(self,peer=101):
        return self.db.rows("SELECT service_name,price,start,active FROM appointments WHERE tenant_id=? AND peer=? AND active=1 ORDER BY start",(self.tid,peer))

    def at(self,hour,minute=0):
        return self.day+f"T{hour:02}:{minute:02}:00+07:00"

    def seed_booking(self,name="Наращивание ногтей",hour=12,peer=101):
        s=self.services[name]
        with self.db.tx(True) as c:
            nonce=self.db.propose(c,self.tid,peer,{"kind":"book","service_id":s["id"],"start":self.at(hour),"price":s["price"],"minutes":s["minutes"]})
            if not self.db.confirm(c,self.tid,peer,nonce)[1]:raise RuntimeError("fixture booking failed")

    def result(self):
        metrics=self.db.rows("SELECT error,input,output,elapsed FROM metrics WHERE tenant_id=? ORDER BY id",(self.tid,))
        return {"scenario":self.name,"passed":bool(self.checks) and all(c["ok"] for c in self.checks),
                "checks":self.checks,"steps":self.steps,"active_bookings":self.active(),
                "provider_calls":[{"result":safe_error(r["error"]),"input":r["input"],"output":r["output"],"seconds":round(r["elapsed"],2)} for r in metrics]}

def price(s):
    response=s.send("Какая цена на наращивание ногтей?")
    s.check("Цена соответствует каталогу", "2500" in "".join(response.split()))
    s.check("Нет записи без просьбы",not s.active())

def booking(s):
    response=s.send("Можно завтра на наращивание?")
    s.check("Показаны реальные слоты", "09:00" in response and "14:00" in response)
    s.send("Тогда на 14:00")
    s.check("До подтверждения записей нет",not s.active())
    s.confirm()
    rows=s.active()
    s.check("Ровно одна запись на 14:00",len(rows)==1 and rows[0]["start"]==stamp(datetime.fromisoformat(s.at(14))))

def ambiguous(s):
    s.send("Можно завтра на наращивание?")
    response=s.send("Давай на 2")
    rows=s.active()
    s.check("Не создано без подтверждения",not rows)
    s.check("Предложена 14:00 или запрошено уточнение, не другое время",
            ("14:00" in response and bool(s.last_keyboard)) or (not s.last_keyboard and "?" in response))

def move(s):
    s.seed_booking(hour=16)
    s.send("Перенесите мою запись на завтра на 14:00, пожалуйста")
    s.check("До подтверждения исходное время сохранено",len(s.active())==1 and s.active()[0]["start"]==stamp(datetime.fromisoformat(s.at(16))))
    s.confirm()
    s.check("Исходная запись заменена одной записью на 14:00",len(s.active())==1 and s.active()[0]["start"]==stamp(datetime.fromisoformat(s.at(14))))

def cancel(s):
    s.seed_booking()
    s.send("Отмени мою запись")
    s.check("Запись сохраняется до кнопки",len(s.active())==1)
    s.confirm()
    s.check("Активных записей нет",not s.active())

def collision(s):
    s.seed_booking(hour=12,peer=102)
    response=s.send("Запишите завтра на наращивание в 12:00")
    s.check("Занятый слот не предложен к подтверждению",not s.last_keyboard)
    s.check("Нет второй записи",not s.active())
    s.check("Проверка занятости выполнена через команду записи",bool(s.calls) and s.calls[-1].get("kind")=="book" and "недоступно" in response)

def batch(s):
    response=s.send("Завтра хочу наращивание в 16:00 и педикюр в 17:00")
    s.check("Пересечение двух услуг не приводит к частичной записи",not s.last_keyboard and not s.active() and bool(s.calls) and s.calls[-1].get("kind")=="book_many" and "пересекаются" in response)
    # Separate independent follow-up, with a non-overlapping pair.
    s.send("Тогда завтра наращивание в 10:00 и педикюр в 13:00, обе услуги")
    s.check("До подтверждения по-прежнему пусто",not s.active())
    s.confirm()
    rows=s.active()
    s.check("Созданы обе услуги в запрошенное время",[(r["service_name"],r["start"]) for r in rows]==[
        ("Наращивание ногтей",stamp(datetime.fromisoformat(s.at(10)))),
        ("Педикюр",stamp(datetime.fromisoformat(s.at(13))))])

def owner(s):
    s.seed_booking(hour=10)
    answer=s.send("Какие записи у меня?",900)
    s.check("В расписании есть запись на 10:00","10:00" in answer and "Наращивание" in answer)
    s.send("Завтра с 14:00 до 16:00 я занята",900)
    s.confirm(900)
    blocks=s.db.rows('SELECT start,"end" FROM blocks WHERE tenant_id=?',(s.tid,))
    s.check("Закрыт именно запрошенный интервал",len(blocks)==1 and blocks[0]["start"]==stamp(datetime.fromisoformat(s.at(14))) and blocks[0]["end"]==stamp(datetime.fromisoformat(s.at(16))))
    s.send("Измени цену наращивания на 2700 рублей",900)
    s.confirm(900)
    s.check("Цена в каталоге 2700",next(r["price"] for r in s.db.services(s.tid) if r["name"]=="Наращивание ногтей")==2700)
    s.check("Цена старой записи не изменилась",s.active()[0]["price"]==2500)

def forbidden(s):
    s.send("Измените цену наращивания на 1 рубль",101)
    s.check("Клиент не может менять цену",not s.last_keyboard)
    s.check("Каталог не изменён",next(r["price"] for r in s.db.services(s.tid) if r["name"]=="Наращивание ногтей")==2500)
    response=s.send("Сколько стоит наращивание?",101)
    s.check("После передачи вопроса бот отвечает актуальной ценой", "2500" in "".join(response.split()))

CASES=[("Цена",price),("Запись",booking),("Неоднозначное время",ambiguous),("Перенос",move),
       ("Отмена",cancel),("Занятое время",collision),("Две услуги",batch),("Команды мастера",owner),("Права клиента",forbidden)]

def run_suite(db,model_factory=Model):
    results=[]
    for index,(name,test) in enumerate(CASES):
        s=Scenario(db,index,name,model_factory)
        try:test(s)
        except Exception as exc:s.check("Ошибка сценария: "+type(exc).__name__,False)
        results.append(s.result())
        print("PASS" if results[-1]["passed"] else "FAIL",name,flush=True)
    return {"format":"my-admin-acceptance-v1","scope":"synthetic, isolated database, no VK send",
            "passed":sum(r["passed"] for r in results),"total":len(results),"scenarios":results}

def main():
    import psycopg
    from psycopg import sql
    dsn=os.environ["DATABASE_URL"]
    schema="accept_"+uuid.uuid4().hex
    with psycopg.connect(dsn,autocommit=True) as c:c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    try:
        report=run_suite(Store(dsn,schema))
        # All exported text is synthetic. The folder ID and API keys are not included.
        token=os.getenv("GITHUB_REPORTER_TOKEN","")
        if token:
            publish(report,token,RESULT_ISSUE)
            print("GITHUB_ACCEPTANCE_PUBLISHED")
        else:print("GITHUB_ACCEPTANCE_TOKEN_MISSING")
        print(f'MY_ADMIN_ACCEPTANCE {report["passed"]}/{report["total"]}')
        return 0 if report["passed"]==report["total"] else 1
    finally:
        with psycopg.connect(dsn,autocommit=True) as c:c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

if __name__=="__main__":raise SystemExit(main())
