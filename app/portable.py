"""Explicit, tenant-scoped Excel export. Never serialize database rows wholesale."""
import json
from io import BytesIO
from zoneinfo import ZoneInfo
from .store import stamp, utcnow, parse_dt, intervals_for

OUTCOMES={"moved":"Перенесена","cancelled":"Отменена","attended":"Пришёл","missed":"Не пришёл"}

def status(r,now):
    if r["outcome"]:return OUTCOMES[r["outcome"]]
    if not r["active"]:return "Закрыта, причина неизвестна"
    if r["end"]<=now:return "Визит не отмечен"
    return "Запланирована" if r["start"]>now else "Идёт"

def client_ref(r):
    return f'vk{r["peer"]}' if r["peer"] else (r["contact_ref"] or f'm{r["origin"] or r["id"]}')

def customers(c,tid):
    people={}
    def person(ref,peer):
        return people.setdefault(ref,dict(ref=ref,peer=peer,name="",phone="",note="",visits=[]))
    for row in c.execute("SELECT DISTINCT peer FROM history WHERE tenant_id=? AND role='user' AND peer>0",(tid,)):
        person("vk"+str(row["peer"]),row["peer"])
    for row in c.execute("SELECT * FROM appointments WHERE tenant_id=? ORDER BY start DESC,id DESC",(tid,)):
        who=person(client_ref(row),row["peer"])
        who["name"]=who["name"] or row["client_name"]
        who["visits"].append(dict(row))
    for row in c.execute("SELECT * FROM contacts WHERE tenant_id=?",(tid,)):
        ref=row["ref"]
        who=person(ref,int(ref[2:]) if ref.startswith("vk") else 0)
        who.update(phone=row["phone"],note=row["note"],name=row["name"] or who["name"])
    return people

def workbook(db,tid):
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    book=Workbook(write_only=True)
    def sheet(title,labels,rows):
        ws=book.create_sheet(title)
        ws.freeze_panes="A2"
        for i,label in enumerate(labels,1):
            ws.column_dimensions[get_column_letter(i)].width=54 if label in ("Текст","Заметка","Диалог VK") else 24
        def add(values,head=False):
            cells=[]
            for value in values:
                cell=WriteOnlyCell(ws)
                if isinstance(value,str):
                    cell.value=ILLEGAL_CHARACTERS_RE.sub("",value)
                    cell.data_type="s"
                else:cell.value=value
                cell.alignment=Alignment(vertical="top",wrap_text=True)
                if head:
                    cell.font=Font(bold=True,color="FFFFFF")
                    cell.fill=PatternFill("solid",fgColor="722940")
                cells.append(cell)
            ws.append(cells)
        add(labels,True)
        count=1
        for row in rows:
            add(row)
            count+=1
        ws.auto_filter.ref=f"A1:{get_column_letter(len(labels))}{count}"
    now=stamp(utcnow())
    with db.tx() as c:
        if db.pg:c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        t=c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone()
        if not t:raise ValueError("Студия не найдена")
        zone=ZoneInfo(t["timezone"])
        def local(s):return parse_dt(s).astimezone(zone).replace(tzinfo=None) if s else None
        def rows(sql):return c.execute(sql,(tid,))
        people=customers(c,tid)
        sheet("Студия",["Параметр","Текст"],[("Название",t["name"]),("Выгружено",local(now)),
              ("Часовой пояс",t["timezone"]),("Сообщество",f'https://vk.ru/club{t["group_id"]}'),
              ("Утреннее расписание",f'{t["morning_hour"]:02}:00' if t["morning_enabled"] else "Нет"),
              ("Напоминания","Да" if t["reminders_enabled"] else "Нет"),
              ("Пояснение","Время местное. Пустые поля означают отсутствие данных. Стоимость записи не подтверждает оплату.")])
        sheet("Клиенты",["Код","Имя","Телефон","VK ID","Диалог VK","Визитов отмечено","Заметка"],
              ((ref,p["name"],p["phone"],str(p["peer"] or ""),f'https://vk.ru/gim{t["group_id"]}?sel={p["peer"]}' if p["peer"] else "",
                sum(r["outcome"]=="attended" for r in p["visits"]),p["note"]) for ref,p in people.items()))
        sheet("Записи",["Номер","Код клиента","Имя","Услуга","Начало","Окончание","Стоимость, ₽","Статус","Создана","Код услуги"],
              ((r["id"],client_ref(r),people[client_ref(r)]["name"],r["service_name"],local(r["start"]),local(r["end"]),
                r["price"],status(r,now),local(r["created"]),r["service_id"]) for r in rows("SELECT * FROM appointments WHERE tenant_id=? ORDER BY start,id")))
        sheet("Услуги",["Код","Услуга","Стоимость, ₽","Минут","Доступна"],
              ((r["id"],r["name"],r["price"],r["minutes"],"Да" if r["active"] else "Нет") for r in rows("SELECT * FROM services WHERE tenant_id=? ORDER BY id")))
        def shifts():
            def version(name,at,h):
                for d,label in enumerate("Пн Вт Ср Чт Пт Сб Вс".split()):
                    for a,b in intervals_for(h,d) or [("Выходной","")]:
                        yield name,local(at),label,a,b
            yield from version("Действует",now,json.loads(t["hours"]))
            for r in rows("SELECT created,profile FROM onboarding WHERE tenant_id=?"):
                yield from version("Из анкеты",r["created"],json.loads(r["profile"])["hours"])
            for r in rows("SELECT * FROM schedule_history WHERE tenant_id=? ORDER BY id DESC"):
                yield from version("До изменения",r["saved"],json.loads(r["hours"]))
        sheet("Графики",["Версия","Дата снимка","День","Начало","Конец"],shifts())
        sheet("Закрытое время",["Начало","Конец"],((local(r["start"]),local(r["end"])) for r in rows("SELECT * FROM blocks WHERE tenant_id=? ORDER BY start")))
        sheet("Знания",["Часть","Текст"],((i//12000+1,t["faq"][i:i+12000]) for i in range(0,len(t["faq"]),12000)))
        sheet("Акции",["Код услуги","Цена, ₽","С","По включительно","Отключена"],((r["service_id"],r["amount"],r["first_day"],r["last_day"],"Нет" if r["active"] else "Да") for r in rows("SELECT * FROM offers WHERE tenant_id=? ORDER BY id")))
        sheet("Лист ожидания",["Клиент","Контакт","Код услуги","Дата","Начало от","Начало до","Закрыто"],
            ((r["name"],r["contact"],r["service_id"],r["wanted"],r["earliest"],r["latest"],"Да" if r["closed"] else "Нет") for r in rows("SELECT * FROM waiting WHERE tenant_id=? ORDER BY id")))
    stream=BytesIO()
    book.save(stream)
    return stream.getvalue()
