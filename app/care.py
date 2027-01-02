"""Private operator follow-up queue and studio shortcuts."""
from datetime import date,timedelta
from zoneinfo import ZoneInfo
import json
from fastapi import Depends,Form,HTTPException
from fastapi.responses import RedirectResponse
from .store import stamp,utcnow,parse_dt,local_label,intervals_for,work_windows
from .ui import page,e,DAYS
from .readiness import issues
from .onboarding import parse_profile

def home(db,t):
    tid=t["id"]
    now=utcnow()
    row=db.rows("""SELECT * FROM appointments WHERE tenant_id=? AND active=1 AND "end">?
        ORDER BY start LIMIT 1""",(tid,stamp(now)))
    label="Пока нет предстоящих визитов"
    if row:
        r=row[0]
        from .portable import client_ref
        people=db.rows("SELECT name FROM contacts WHERE tenant_id=? AND ref=?",(tid,client_ref(r)))
        name=(people and people[0]["name"]) or r["client_name"] or f'VK {r["peer"]}'
        label=f'<a href="/studio/{tid}/booking/{r["id"]}">{"Сейчас" if r["start"]<=stamp(now) else "Ближайшая запись"} · {e(name)} · {e(r["service_name"])} · {local_label(t,parse_dt(r["start"]))}</a>'
    n=db.rows("SELECT count(*) n FROM attention WHERE tenant_id=?",(tid,))[0]["n"]
    return f"""<section><h2>{label}</h2><div class="row"><a class="btn" href="/studio/{tid}/booking/new">+ Запись</a>
    <a class="btn secondary" href="/studio/{tid}/dialogs">Диалоги</a>
    <a class="btn secondary" href="/studio/{tid}#inbox">Передано вам · {n}</a></div>
    <details><summary>Переезд и копия данных</summary><p>Порядок переноса из таблицы</p><div class="row">
    <a href="/studio/{tid}/import?kind=services">1. Прайс</a><a href="/studio/{tid}/import?kind=people">2. Клиенты</a>
    <a href="/studio/{tid}/import">3. Будущие визиты</a></div><p><a href="/studio/{tid}/data.xlsx">Скачать мои данные в Excel</a></p></details></section>"""

def restore_panel(db,t,hidden):
    tid=t["id"]
    last=db.rows("SELECT * FROM schedule_history WHERE tenant_id=? ORDER BY id DESC LIMIT 1",(tid,))
    if not last:return ""
    old=last[0];h=json.loads(old["hours"])
    summary="".join(f'<p>{DAYS[i]} · {e(", ".join(a+"–"+b for a,b in intervals_for(h,i)) or "выходной")}</p>' for i in range(7))
    zone=ZoneInfo(t["timezone"])
    conflicts=[]
    for r in db.rows('SELECT id,start,"end" FROM appointments WHERE tenant_id=? AND active=1 AND start>? ORDER BY start',(tid,stamp(utcnow()))):
        start=parse_dt(r["start"]).astimezone(zone)
        if not any(a<=start and parse_dt(r["end"])<=b for a,b in work_windows(dict(t,hours=old["hours"]),start.date())):
            conflicts.append(f'<a href="/studio/{tid}/booking/{r["id"]}">{local_label(t,start)}</a>')
    notice=f'<p class="notice">Вне этого графика останутся записи ({len(conflicts)}) · {", ".join(conflicts[:5])}</p>' if conflicts else ""
    return f"""<section><details><summary>Вернуть график до изменения {local_label(t,parse_dt(old["saved"]))}</summary>
    {summary}{notice}<p>Визиты и закрытые даты сохранятся.</p><form method="post" action="/studio/{tid}/hours/restore">{hidden}
    <button class="secondary" name="version" value="{old['id']}">Применить этот график</button></form></details></section>"""

def install(app,db,admin,access,check,hidden):
    @app.post("/studio/{tid}/hours/restore")
    def restore(tid:int,version:int=Form(),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        with db.tx(True) as c:
            old=c.execute("SELECT id,hours FROM schedule_history WHERE tenant_id=? ORDER BY id DESC LIMIT 1",(tid,)).fetchone()
            if not old or old["id"]!=version:raise HTTPException(409,"График изменился. Обновите страницу.")
            c.execute("INSERT INTO schedule_history(tenant_id,saved,hours) SELECT id,?,hours FROM tenants WHERE id=?",(stamp(utcnow()),tid))
            c.execute("UPDATE tenants SET hours=? WHERE id=?",(old["hours"],tid))
        return RedirectResponse(f"/studio/{tid}#hours",303)

    @app.get("/master-admin/care")
    def queue(q:str="",scope:str="",_=Depends(admin)):
        from .pilot import trial_text
        now=utcnow()
        today=now.astimezone(ZoneInfo("Asia/Krasnoyarsk")).date()
        cards=[]
        data=db.rows("""SELECT o.id draft,o.kind,o.profile,o.tenant_id,a.login,a.vk_profile,a.vk_group,a.active,a.trial_started,
                a.notification_checked,a.training_step,m.note,m.due,m.revision
            FROM onboarding o LEFT JOIN master_accounts a ON o.id=a.draft_id
            LEFT JOIN followups m ON m.draft_id=o.id ORDER BY o.id DESC""")
        studios={r["id"]:r for r in db.rows("SELECT * FROM tenants")}
        covered={r["tenant_id"] for r in data}
        data.extend(dict(draft=None,tenant_id=i,kind="direct") for i in studios if i not in covered)
        for r in data:
            tid=r["tenant_id"];did=r["draft"];t=studios.get(tid)
            name=t["name"] if t else parse_profile(r["profile"]).name
            identity=[name,r.get("login"),r.get("vk_profile"),r.get("vk_group"),t and t["group_id"],r.get("note")]
            if q.strip().casefold() not in " ".join(str(x) for x in identity if x).casefold():continue
            due=r.get("due") or ""
            urgent=bool(due and due<=str(today))
            warnings=issues(db,t,now) if t else []
            if t:
                failures=db.rows("SELECT count(*) n FROM inbox WHERE tenant_id=? AND done=2",(tid,))[0]["n"]
                if failures or t["poll_gap_at"]:warnings.append("Проверьте пропущенные сообщения")
            if r.get("active")==0:stage="Доступ закрыт"
            elif not r.get("login"):stage="Проверить доступ мастера"
            elif not t:stage="Подключить группу"
            elif warnings:stage="Проверить подключение"
            elif not r["notification_checked"]:stage="Проверить уведомление"
            elif r["kind"]=="test":stage="Тест"
            elif not r["trial_started"]:stage="Проверить запись и запустить пилот"
            else:
                zone=ZoneInfo(t["timezone"])
                days=30-(now.astimezone(zone).date()-parse_dt(r["trial_started"]).astimezone(zone).date()).days
                stage="Обсудить продолжение" if days<=3 else "Пилот идёт"
                urgent=urgent or days<=3
            if scope=="due" and not urgent or scope=="issues" and not warnings or scope=="new" and t:continue
            details=f'<p>{e(trial_text(r,t))}</p>' if r.get("trial_started") else ""
            links=f'<a href="/onboarding/{did}">Анкета и доступ</a>' if did else ""
            if t:links+=f' <a href="/studio/{tid}">Кабинет</a> <a href="/master-admin/review/{tid}">Проверить ответы</a> <a href="/studio/{tid}/import">Переезд</a>'
            form=""
            if did:
                form=f"""<details><summary>Заметка и следующий контакт</summary><form method="post" action="/master-admin/care/{did}">{hidden()}
                <input type="hidden" name="revision" value="{r['revision'] or 0}"><label>Видно только администратору<textarea name="note" maxlength="1500">{e(r['note'] or '')}</textarea></label>
                <label>Связаться (Красноярск) · уберите дату, когда вопрос решён<input type="date" name="due" value="{e(due)}"></label>
                <button>Сохранить</button></form></details>"""
            badge=f'<b>Связаться {date.fromisoformat(due):%d.%m.%Y}</b>' if due else ""
            card=f"""<section id="draft{did or 's'+str(tid)}"><div class="sectionhead"><h2>{e(name)}</h2><span class="pill">{stage}</span></div>
            {badge} {e(r.get("vk_profile") or "")}{details}<p>{e(" · ".join(warnings))}</p>
            <div class="row">{links}</div><p style="white-space:pre-wrap">{e(r.get("note") or "")}</p>{form}</section>"""
            cards.append((not urgent,not bool(warnings),due or "9999",card))
        body=f"""<p><a href="/">← Управление сервисом</a> · <a href="/master-admin/leads">Заявки</a> · <a href="/master-admin/feedback">Обратная связь</a></p>
        <h1>Сопровождение мастеров · {len(cards)}</h1><section><form class="row"><input type="search" name="q" value="{e(q)}" placeholder="Имя, VK, логин или заметка">
        <select name="scope">"""+''.join(f'<option value="{k}" {"selected" if scope==k else ""}>{v}</option>' for k,v in (("","Все"),("due","Пора связаться"),("issues","Проблемы подключения"),("new","Без группы")))+"""</select><button>Показать</button></form></section>"""
        return page("Сопровождение",body+("".join(c[-1] for c in sorted(cards)) or "<p>По этому фильтру никого нет.</p>"))

    @app.post("/master-admin/care/{did}")
    def task(did:int,note:str=Form("",max_length=1500),due:str=Form(""),revision:int=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:when=date.fromisoformat(due).isoformat() if due else ""
        except ValueError:raise HTTPException(400,"Проверьте дату")
        with db.tx(True) as c:
            if not c.execute("SELECT 1 FROM onboarding WHERE id=?",(did,)).fetchone():raise HTTPException(404)
            prior=c.execute("SELECT revision FROM followups WHERE draft_id=?",(did,)).fetchone()
            if (prior["revision"] if prior else 0)!=revision:raise HTTPException(409,"Заметка уже изменена. Обновите страницу.")
            c.execute("""INSERT INTO followups(draft_id,note,due,revision) VALUES(?,?,?,?)
                    ON CONFLICT(draft_id) DO UPDATE SET note=excluded.note,due=excluded.due,revision=excluded.revision""",
                    (did,note.strip(),when,revision+1))
        return RedirectResponse(f"/master-admin/care#draft{did}",303)

    @app.get("/master-admin/review/{tid}")
    def review(tid:int,peer:int=0,before:int=0,day:date|None=None,_=Depends(admin)):
        from .store import visit_price
        from .portable import status
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        zone=ZoneInfo(t["timezone"])
        now=utcnow()
        day=day or now.astimezone(zone).date()
        if not 2000<=day.year<=2200:raise HTTPException(400)
        recent=db.rows("""SELECT peer,max(id) latest FROM history WHERE tenant_id=?
            GROUP BY peer ORDER BY latest DESC LIMIT 50""",(tid,))
        if not peer and recent:peer=recent[0]["peer"]
        rows=db.rows("""SELECT h.id,h.content,h.role,h.created,o.sent,o.attempts FROM history h
            LEFT JOIN outbox o ON o.tenant_id=h.tenant_id AND o.peer=h.peer AND o.dedup=h.reply_key
            WHERE h.tenant_id=? AND h.peer=? AND h.id<? ORDER BY h.id DESC LIMIT 81""",
            (tid,peer,before or 9223372036854775807))
        labels={"assistant":"Помощник","user":"Клиент","manual":"Ответ мастера","owner_user":"Мастер",
                "owner_assistant":"Помощник мастеру","suppressed":"Автоответ снят"}
        messages=""
        for r in reversed(rows[:80]):
            when=local_label(t,parse_dt(r["created"])) if r["created"] else ""
            delivery={1:"VK принял",2:"отправка отменена",0:"ожидает отправки"}.get(r["sent"],"")
            if r["attempts"] and r["sent"]==0:delivery="повтор отправки"
            who=labels.get(r["role"],"Событие")
            messages+=f'<article class="msg-{e(r["role"])}"><small>{who} · {when} {delivery}</small><div>{e(r["content"])}</div></article>'
        if len(rows)>80:messages=f'<a href="?peer={peer}&before={rows[79]["id"]}&day={day}">← Ранее</a>'+messages
        links="".join(f'<option value="{r["peer"]}" {"selected" if r["peer"]==peer else ""}>VK {r["peer"]}</option>' for r in recent)
        if peer and not any(r["peer"]==peer for r in recent):links+=f'<option selected value="{peer}">VK {peer}</option>'
        prices=""
        with db.tx() as c:
            for s in c.execute("SELECT * FROM services WHERE tenant_id=? AND active=1 ORDER BY name",(tid,)).fetchall():
                price=visit_price(c,tid,s,str(day))
                prices+=f'<p>{e(s["name"])} · {s["minutes"]} мин · <b>{price} ₽</b></p>'
        hours=", ".join(a+"–"+b for a,b in intervals_for(json.loads(t["hours"]),day.weekday())) or "Выходной"
        from datetime import datetime,time
        start=datetime.combine(day,time.min,zone)
        slots=db.rows("""SELECT start,"end",service_name,peer FROM appointments WHERE tenant_id=? AND active=1 AND start<? AND "end">?
          UNION ALL SELECT start,"end",'Закрыто',0 FROM blocks WHERE tenant_id=? AND start<? AND "end">? ORDER BY start""",
          (tid,stamp(start+timedelta(days=1)),stamp(start))*2)
        booked="".join(f'<p>{parse_dt(r["start"]).astimezone(zone):%H:%M}–{parse_dt(r["end"]).astimezone(zone):%H:%M} · {e(r["service_name"])} {"· этот клиент" if peer and r["peer"]==peer else ""}</p>' for r in slots)
        visits=db.rows('SELECT * FROM appointments WHERE tenant_id=? AND peer=? AND peer>0 ORDER BY start DESC LIMIT 8',(tid,peer))
        log="".join(f'<p><a href="/studio/{tid}/booking/{r["id"]}">{local_label(t,parse_dt(r["start"]))} · {e(r["service_name"])} · {r["price"]} ₽ · {e(status(r,stamp(now)))}</a></p>' for r in visits)
        return page("Проверка диалога",f"""<style>
        .inspect{{display:grid;grid-template-columns:1.2fr 1fr;gap:16px;align-items:start}}
        .inspect>*{{min-width:0;overflow-wrap:anywhere}}.inspect article{{white-space:pre-wrap;background:#f6f3ef;border-radius:16px;padding:12px;margin:9px 10% 9px 0}}
        .inspect .msg-assistant,.inspect .msg-manual,.inspect .msg-owner_assistant{{margin:9px 0 9px 10%;background:#e8f2ed}}
        .inspect .msg-suppressed{{background:#ffe5dd}}@media(max-width:800px){{.inspect{{grid-template-columns:1fr}}}}
        </style><a href="/master-admin/care">← Сопровождение</a><h1>{e(t["name"])}</h1>
        <section><form class="row"><label>Последние диалоги<select name="peer">{links}</select></label>
        <label>Дата для сверки расписания<input type="date" name="day" value="{day}"></label>
        <button>Показать</button><a href="/studio/{tid}/dialogs?peer={peer}">Управление ответами</a></form></section>
        <div class="inspect"><section><h2>Диалог VK {peer or ""}</h2>{messages or "Пока нет сообщений"}</section>
        <div><section><h2>Визиты клиента</h2>{log or "Записей нет"}</section>
        <section><h2>{day:%d.%m.%Y} · {hours}</h2><p>{e(t["timezone"])}</p>{booked or "Броней и блокировок нет"}</section>
        <section><h2>Цены на выбранную дату</h2>{prices}</section>
        <section><h2>База знаний</h2><p style="white-space:pre-wrap">{e(t["faq"])}</p>
        <small>Здесь текущие настройки. В момент ответа они могли отличаться.</small></section></div></div>""")
