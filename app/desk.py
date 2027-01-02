"""Master tools using the same studio permission and calendar as the main cabinet."""
from datetime import datetime, date, timedelta, time
from zoneinfo import ZoneInfo
from fastapi import Depends, Form, HTTPException
from fastapi.responses import Response, RedirectResponse
from . import portable
from .ui import e
from .agent import dialog_link
from .store import utcnow, stamp, local_label, parse_dt

def install(app,db,access,check,hidden,studio,page):
    def go(tid,path):
        return RedirectResponse(f"/studio/{tid}/{path}",303)

    @app.get("/studio/{tid}/data.xlsx")
    def export(tid:int,_=Depends(access)):
        studio(tid)
        return Response(portable.workbook(db,tid),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition":f'attachment; filename="my-admin-{tid}-{utcnow():%Y%m%d}.xlsx"'})

    from .transfer import install as transfer_routes
    transfer_routes(app,db,access,check,hidden,studio,page)

    def directory(tid):
        with db.tx() as c:return portable.customers(c,tid)

    @app.get("/studio/{tid}/clients")
    def clients(tid:int,q:str="",_=Depends(access)):
        t=studio(tid)
        now=stamp(utcnow())
        body=f"""<form class="row"><label>Имя, телефон или VK<input name="q" value="{e(q)}"></label><button>Найти</button>
        <a class="btn secondary" href="/studio/{tid}/data.xlsx">Скачать данные Excel</a></form>
        <p class="muted">Файл содержит данные всех клиентов, включая записи за всё время, независимо от поиска.</p>"""
        body+=f'<a class="btn secondary" href="/studio/{tid}/import?kind=people">Загрузить клиентов</a> <a class="btn secondary" href="/studio/{tid}/import">Перенести записи из таблицы</a>'
        cards=[]
        for ref,p in directory(tid).items():
            digits="".join(ch for ch in q if ch.isdigit())
            number="".join(ch for ch in p["phone"] if ch.isdigit())
            if q.strip().casefold() not in " ".join([ref,p["name"],p["phone"]]).casefold() and not (
                len(digits)>=4 and all(ch in "+()- .0123456789" for ch in q) and
                (digits in number or len(digits)==11 and digits[0] in "78" and digits[1:]==number[-10:])):continue
            count=sum(v["outcome"]=="attended" for v in p["visits"])
            future=[v for v in p["visits"] if v["active"] and v["start"]>now]
            next_date=local_label(t,parse_dt(future[-1]["start"])) if future else "нет"
            cards.append(f"""<div class="attention"><div><a href="/studio/{tid}/clients/{ref}"><b>{e(p["name"] or ref)}</b> · {ref}</a>
            <br>{e(p["phone"])} <small>Посещений · {count} · Следующая запись · {e(next_date)}</small></div>
            <a class="btn quiet" href="/studio/{tid}/booking/new?ref={ref}">Записать</a></div>""")
        return page(t,"Клиенты",body+("".join(cards) or "<p>Клиентов не найдено</p>"),_.master)

    @app.get("/studio/{tid}/clients/{ref}")
    def detail(tid:int,ref:str,_=Depends(access)):
        t=studio(tid)
        person=directory(tid).get(ref)
        if not person:raise HTTPException(404)
        now=stamp(utcnow())
        body=f"""<p><a href="/studio/{tid}/clients">Все клиенты</a> · {ref}</p>
        <form method="post">{hidden(_)}<label>Имя<input name="name" maxlength="160" value="{e(person['name'])}"></label>
        <label>Телефон<input type="tel" name="phone" maxlength="48" value="{e(person['phone'])}"></label>
        <label>Заметка для себя · помощник её не видит<textarea name="note" maxlength="3000">{e(person['note'])}</textarea></label>
        <button>Сохранить</button></form><hr><a class="btn" href="/studio/{tid}/booking/new?ref={ref}">Записать снова</a>"""
        if person["peer"]:body+=f' <a class="btn secondary" href="{e(dialog_link(t["group_id"],person["peer"]))}">Диалог VK</a>'
        body+="<h2>История записей</h2>"
        for v in person["visits"]:
            body+=f'<p><a href="/studio/{tid}/booking/{v["id"]}">{e(local_label(t,parse_dt(v["start"])))} · {e(v["service_name"])} · {v["price"]} ₽</a> · {portable.status(v,now)}</p>'
        return page(t,"Карточка клиента",body,_.master)

    @app.post("/studio/{tid}/clients/{ref}")
    def update(tid:int,ref:str,name:str=Form("",max_length=160),phone:str=Form("",max_length=48),
               note:str=Form("",max_length=3000),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        if ref not in directory(tid):raise HTTPException(404)
        with db.tx(True) as c:
            c.execute("""INSERT INTO contacts(tenant_id,ref,name,phone,note) VALUES(?,?,?,?,?)
                ON CONFLICT(tenant_id,ref) DO UPDATE SET name=excluded.name,phone=excluded.phone,note=excluded.note""",
                (tid,ref,name.strip(),phone.strip(),note.strip()))
        return go(tid,"clients/"+ref)

    @app.post("/studio/{tid}/booking/{aid}/attendance")
    def mark(tid:int,aid:int,outcome:str=Form(""),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        if outcome not in ("attended","missed",""):raise HTTPException(400)
        with db.tx(True) as c:
            if not c.execute('UPDATE appointments SET outcome=? WHERE tenant_id=? AND id=? AND active=1 AND "end"<=?',
                             (outcome,tid,aid,stamp(utcnow()))).rowcount:raise HTTPException(409,"Сначала дождитесь конца визита")
        return go(tid,f"booking/{aid}")

    def today(t):return utcnow().astimezone(ZoneInfo(t["timezone"])).date()
    def select(tid):
        opts="".join(f'<option value="{s["id"]}">{e(s["name"])} · {s["price"]} ₽ · {s["minutes"]} мин.</option>' for s in db.services(tid))
        return f'<label>Услуга<select required name="sid">{opts}</select></label>'

    @app.get("/studio/{tid}/offers")
    def offers(tid:int,_=Depends(access)):
        t=studio(tid)
        day=today(t)
        body=f"""<p>Цена действует на новые записи по дате визита включительно. При переносе сохраняется согласованная цена. Если обычная цена ниже, применяем её.</p>
        <form method="post">{hidden(_)}{select(tid)}<label>Цена по акции, ₽<input required type="number" name="amount" min="0"></label>
        <div class="splitfields"><label>С<input required type="date" name="first" value="{day}"></label>
        <label>По<input required type="date" name="last" value="{day+timedelta(days=6)}"></label></div><button>Создать акцию</button></form>"""
        for r in db.rows("""SELECT o.*,s.name,s.active available,s.price FROM offers o JOIN services s ON s.id=o.service_id AND s.tenant_id=o.tenant_id
                           WHERE o.tenant_id=? ORDER BY o.id DESC""",(tid,)):
            label="Отключена" if not r["active"] else "Завершена" if r["last_day"]<str(day) else "Услуга скрыта" if not r["available"] else "Запланирована" if r["first_day"]>str(day) else "Действует"
            body+=f'<hr><b>{e(r["name"])} · {r["amount"]} ₽</b><p>{r["first_day"]} — {r["last_day"]} · {label}</p>'
            if r["active"] and r["last_day"]>=str(day):
                body+=f'<form method="post" action="/studio/{tid}/offers/{r["id"]}/off">{hidden(_)}<button class="secondary">Отключить акцию</button></form>'
        return page(t,"Акции",body,_.master)

    @app.post("/studio/{tid}/offers")
    def offer(tid:int,sid:int=Form(),amount:int=Form(),first:date=Form(),last:date=Form(),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        t=studio(tid)
        with db.tx(True) as c:
            s=c.execute("SELECT price FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,sid)).fetchone()
            if not s or not 0<=amount<s["price"] or last<max(today(t),first):
                raise HTTPException(400,"Проверьте даты и укажите цену ниже обычной")
            if c.execute("SELECT 1 FROM offers WHERE tenant_id=? AND service_id=? AND active=1 AND first_day<=? AND last_day>=?",(tid,sid,str(last),str(first))).fetchone():
                raise HTTPException(409,"На эти даты уже есть акция")
            c.execute("INSERT INTO offers(tenant_id,service_id,amount,first_day,last_day) VALUES(?,?,?,?,?)",(tid,sid,amount,str(first),str(last)))
        return go(tid,"offers")

    @app.post("/studio/{tid}/offers/{oid}/off")
    def off(tid:int,oid:int,csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        with db.tx(True) as c:c.execute("UPDATE offers SET active=0 WHERE tenant_id=? AND id=?",(tid,oid))
        return go(tid,"offers")

    @app.get("/studio/{tid}/waiting")
    def waiting(tid:int,_=Depends(access)):
        t=studio(tid)
        day=today(t)
        body=f"""<p>Окна проверяются при открытии страницы. При подключённом VK помощник также проверяет лист каждые пять минут и сообщает вам о подходящем времени. Свяжитесь с клиентом и создайте запись после согласования. Автоматических сообщений и брони нет.</p>
        <form method="post">{hidden(_)}<label>Клиент<input name="name" required maxlength="160"></label>
        <label>Телефон или VK<input name="contact" required maxlength="160"></label>{select(tid)}
        <label>Желаемая дата<input type="date" required name="wanted" min="{day}" max="{day+timedelta(days=60)}"></label>
        <div class="splitfields"><label>Начать с<input required type="time" name="earliest" value="08:00"></label>
        <label>Начать до включительно<input required type="time" name="latest" value="21:00"></label></div>
        <button>Добавить в ожидание</button></form><hr><a href="/studio/{tid}/waiting">Проверить окошки</a>"""
        slots={}
        for r in db.rows("""SELECT w.*,s.name service,s.active FROM waiting w JOIN services s ON s.id=w.service_id AND s.tenant_id=w.tenant_id
                          WHERE w.tenant_id=? AND closed=0 ORDER BY wanted,id""",(tid,)):
            key=(r["service_id"],r["wanted"])
            found=[]
            if r["active"] and r["wanted"]>=str(day):
                if key not in slots:slots[key]=[a[11:16] for a in db.available(tid,*key)]
                found=[x for x in slots[key] if r["earliest"]<=x<=r["latest"]]
            label="Можно предложить "+", ".join(found) if found else "Дата прошла" if r["wanted"]<str(day) else "Время пока занято" if r["active"] else "Услуга скрыта"
            action=f'<a class="btn" href="/studio/{tid}/booking/new?wid={r["id"]}&clock={found[0]}">Записать</a>' if found else ""
            body+=f"""<hr><b>{e(r["name"])} · {e(r["contact"])}</b><p>{e(r["service"])} · {r["wanted"]} · {r["earliest"]}–{r["latest"]}</p>
            <p class="notice">{label}</p><form method="post" action="/studio/{tid}/waiting/{r['id']}/close">{hidden(_)}
            {action} <button class="secondary">Закрыть ожидание</button></form>"""
        return page(t,"Лист ожидания",body,_.master)

    @app.post("/studio/{tid}/waiting/{wid}/close")
    def close(tid:int,wid:int,csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        with db.tx(True) as c:c.execute("UPDATE waiting SET closed=1 WHERE tenant_id=? AND id=?",(tid,wid))
        return go(tid,"waiting")

    @app.post("/studio/{tid}/waiting")
    def wait(tid:int,sid:int=Form(),name:str=Form(max_length=160),contact:str=Form(max_length=160),
             wanted:date=Form(),earliest:time=Form(),latest:time=Form(),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        day=today(studio(tid))
        if (not name.strip() or not contact.strip() or earliest.tzinfo or latest.tzinfo or earliest>latest
            or not day<=wanted<=day+timedelta(days=60) or sid not in [s["id"] for s in db.services(tid)]):
            raise HTTPException(400,"Проверьте клиента, услугу, дату и время")
        with db.tx(True) as c:
            c.execute("INSERT INTO waiting(tenant_id,service_id,name,contact,wanted,earliest,latest) VALUES(?,?,?,?,?,?,?)",
                (tid,sid,name.strip(),contact.strip(),str(wanted),earliest.strftime("%H:%M"),latest.strftime("%H:%M")))
        return go(tid,"waiting")

    @app.post("/studio/{tid}/day")
    def set_day(tid:int,day:date=Form(),mode:str=Form(),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        with db.tx(True) as c:
            t=c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone()
            if not t or day<today(t) or day.year>2200 or mode not in ("open","close"):raise HTTPException(400)
            if mode=="open":
                c.execute("DELETE FROM blocks WHERE tenant_id=? AND closed_day=?",(tid,str(day)))
            elif not c.execute("SELECT 1 FROM blocks WHERE tenant_id=? AND closed_day=?",(tid,str(day))).fetchone():
                start=datetime.combine(day,time.min,ZoneInfo(t["timezone"]))
                c.execute('INSERT INTO blocks(tenant_id,start,"end",closed_day) VALUES(?,?,?,?)',(tid,stamp(start),stamp(start+timedelta(days=1)),str(day)))
        return go(tid,f"day?day={day}")

    @app.get("/studio/{tid}/day")
    def agenda(tid:int,day:date|None=None,_=Depends(access)):
        from datetime import datetime
        t=studio(tid)
        zone=ZoneInfo(t["timezone"])
        day=day or today(t)
        if not 1900<=day.year<=2200:raise HTTPException(400)
        start=datetime.combine(day,time.min,zone)
        end=start+timedelta(days=1)
        now=stamp(utcnow())
        appts=db.rows("""SELECT * FROM appointments WHERE tenant_id=? AND active=1
            AND start<? AND "end">? ORDER BY start""",(tid,stamp(end),stamp(start)))
        blocks=db.rows('SELECT * FROM blocks WHERE tenant_id=? AND start<? AND "end">?',(tid,stamp(end),stamp(start)))
        contacts={p["ref"]:p for p in db.rows("SELECT * FROM contacts WHERE tenant_id=?",(tid,))}
        body=f"""<style>@media print{{header,.noprint,.site-home>p,.btn{{display:none!important}}section{{border:0;box-shadow:none}}.attention{{break-inside:avoid}}}}</style>
        <p>{e(t["name"])} · {e(t["timezone"])} · Записей {len(appts)} · Отмечено посещений {sum(a['outcome']=='attended' for a in appts)}</p>
        <div class="row noprint"><a class="btn secondary" href="?day={day-timedelta(days=1)}">← День</a>
        <a class="btn secondary" href="/studio/{tid}/day">Сегодня</a>
        <a class="btn secondary" href="?day={day+timedelta(days=1)}">День →</a>
        <a class="btn" href="/studio/{tid}/booking/new">+ Запись</a><button class="quiet" onclick="window.print()">Печать / PDF</button></div>"""
        if day>=today(t):
            closed=any(r["closed_day"] for r in blocks)
            label="Открыть день снова" if closed else "Закрыть для новых записей"
            body+=f"""<form method="post" class="noprint">{hidden(_)}<input type="hidden" name="day" value="{day}">
            <p>{"День закрыт. " if closed else ""}Сохранятся все записи ({len(appts)}) и отдельные перерывы. Клиенты не получат уведомлений.</p>
            <button class="secondary" name="mode" value="{'open' if closed else 'close'}">{label}</button></form>"""
        blocks=[r for r in blocks if not r["closed_day"]]
        next_found=False
        for a in sorted(appts+blocks,key=lambda r:r["start"]):
            label=f'{max(start,parse_dt(a["start"])):%H:%M}' if a["start"]<stamp(start) else parse_dt(a["start"]).astimezone(zone).strftime("%H:%M")
            label+="–"+("24:00" if a["end"]>=stamp(end) else parse_dt(a["end"]).astimezone(zone).strftime("%H:%M"))
            if "peer" not in a:
                body+=f'<p class="notice">{label} · Время закрыто</p>'
                continue
            info=contacts.get(portable.client_ref(a),{})
            name=info.get("name") or a["client_name"] or f'VK {a["peer"]}'
            mark=portable.status(a,now)
            if not next_found and a["start"]>now:
                mark="Следующая запись"
                next_found=True
            body+=f"""<div class="attention"><div><strong>{label} · {e(name)}</strong><br>{e(a["service_name"])} · {a["price"]} ₽
                <br>{e(info.get("phone",""))} <small>{mark}</small></div>
                <a class="btn secondary" href="/studio/{tid}/booking/{a['id']}">Открыть</a></div>"""
        if not appts:body+="<p>На этот день записей пока нет.</p>"
        return page(t,day.strftime("%d.%m.%Y"),body,_.master)
