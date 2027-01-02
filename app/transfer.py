"""Paste values from a spreadsheet. Never open formulas or send notifications."""
import csv
import hashlib
import json
from datetime import datetime,timedelta
from fastapi import Depends,Form,HTTPException
from . import manual
from .store import collision,visit_price
from .ui import e

def batch(db,tid,text,expected=""):
    lines=[s for s in text.splitlines() if s.strip()]
    if not 1<=len(lines)<=200:raise ValueError("Вставьте от 1 до 200 строк за один раз")
    rows=[]
    with db.tx(True) as c:
        t=manual.studio(c,tid)
        services={}
        for r in c.execute("SELECT * FROM services WHERE tenant_id=? AND active=1",(tid,)):
            services.setdefault(r["name"].strip().casefold(),[]).append(r)
        for i,line in enumerate(lines,1):
            try:
                values=[v.strip() for v in next(csv.reader([line],delimiter="\t" if "\t" in line else ";",strict=True))]
                if len(values)==4:values.append("")
                day,clock,name,title,phone=values
                when=datetime.strptime(day+" "+clock,"%d.%m.%Y %H:%M")
                start=manual.local_time(when.isoformat(),t)
            except (ValueError,csv.Error,OverflowError):
                raise ValueError(f"Строка {i}. Проверьте столбцы, дату и время") from None
            if not 1<=len(name)<=160 or len(phone)>48:raise ValueError(f"Строка {i}. Проверьте имя и телефон")
            choices=services.get(title.casefold(),[])
            if len(choices)!=1:raise ValueError(f"Строка {i}. Услуга должна точно соответствовать одной доступной позиции прайса")
            s=choices[0]
            if not 2000<=when.year<=2200:raise ValueError(f"Строка {i}. Проверьте год")
            end=start+timedelta(minutes=s["minutes"])
            if not manual.manual_window(t,start,end) or collision(c,tid,start,end) or any(r[0]<end and r[1]>start for r in rows):
                raise ValueError(f"Строка {i}. Время занято, вне графика или в прошлом")
            rows.append((start,end,name,phone,s["id"],s["name"],visit_price(c,tid,s,str(start.date()))))
        digest=hashlib.sha256(json.dumps([tid,t["timezone"],rows],default=str).encode()).hexdigest()
        if expected:
            if digest!=expected:raise ValueError("Данные изменились. Проверьте список ещё раз")
            for start,end,name,phone,sid,title,price in rows:
                manual.add(db,tid,sid,start.replace(tzinfo=None).isoformat(),name,phone=phone,connection=c)
    return rows,digest

def install(app,db,access,check,hidden,studio,page):
    def screen(tid,a,text="",note="",preview=None):
        t=studio(tid)
        body=f"""<p><a href="/studio/{tid}/clients">← Клиенты</a></p>{note}
        <p>Скопируйте из Excel будущие визиты без заголовков. Столбцы по порядку — дата, время, имя, услуга, телефон (по желанию). Подойдёт и текст через точку с запятой.</p>
        <p>Услуги должны быть в прайсе. Берём текущую длительность и цену с учётом акции на день визита. Каждый визит создаёт отдельную карточку без привязки к VK. Рассылок не будет.</p>"""
        if preview:
            items,digest=preview
            body+="<h2>Проверьте визиты</h2>"+"".join(f"<p>{s:%d.%m.%Y %H:%M}–{z:%H:%M} · {e(n)} · {e(p)} · {e(title)} · {price} ₽</p>" for s,z,n,p,sid,title,price in items)
            body+=f'<form method="post">{hidden(a)}<textarea hidden name="text">{e(text)}</textarea><button name="expected" value="{digest}">Добавить записи ({len(items)})</button></form>'
        body+=f"""<form method="post">{hidden(a)}<label>До 200 строк<textarea name="text" required maxlength="80000" rows="7" placeholder="24.01.2027;10:00;Анна;Маникюр;+7…">{e(text)}</textarea></label><button class="secondary">Проверить без сохранения</button></form>"""
        return page(t,"Перенос записей",body,a.master)
    @app.get("/studio/{tid}/import")
    def start(tid:int,_=Depends(access)):return screen(tid,_)
    @app.post("/studio/{tid}/import")
    def submit(tid:int,text:str=Form(max_length=80000),expected:str=Form(""),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        try:result=batch(db,tid,text,expected)
        except ValueError as exc:return screen(tid,_,text,f'<p class="notice">{e(str(exc))}. Ничего не добавлено.</p>')
        if expected:return page(studio(tid),"Записи добавлены",f'<p>Добавлено визитов — {len(result[0])}.</p><a href="/studio/{tid}/day?day={result[0][0][0].date()}">Открыть день</a>',_.master)
        return screen(tid,_,text,preview=result)
