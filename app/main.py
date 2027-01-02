"""Mobile-friendly operator console, restricted to SSH tunnel for the pilot."""
import json
import os
import re
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Form, HTTPException, Depends, Request, File, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .store import Store, visit_price, validate_hours, utcnow, stamp, parse_dt, local_label
from .agent import Agent, dialog_link
from .vk import Workers, diagnose
from .readiness import readiness
from .reporter import run as run_reporter

from .ui import e, page, calendar, services_panel, hours_panel
from . import onboarding as ob
from . import desk, portable, manual, access, master, pilot

def create_app(db=None, start_workers=True, public_only=False):
    db=db or Store.runtime()
    workers=Workers(db,Agent(db))
    @asynccontextmanager
    async def lifespan(app):
        if start_workers:
            threading.Thread(target=workers.supervise,daemon=True).start()
            threading.Thread(target=run_reporter,args=(db,workers),daemon=True).start()
        yield
        workers.stop.set()
    app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
    auth=HTTPBasic(auto_error=False)
    csrf=secrets.token_urlsafe(32)
    def valid_admin(c):
        password=os.getenv("ADMIN_PASSWORD","")
        return bool(not public_only and c and password and c.username=="admin" and secrets.compare_digest(c.password.encode(),password.encode()))
    def admin(c:HTTPBasicCredentials|None=Depends(auth)):
        if public_only:raise HTTPException(404)
        if not valid_admin(c):raise HTTPException(401,"Неверный логин или пароль",headers={"WWW-Authenticate":"Basic"})
        return access.Access(csrf)
    def studio_access(tid:int,request:Request,c:HTTPBasicCredentials|None=Depends(auth)):
        # Authorization is checked centrally on every studio route, including POSTs.
        a=access.session(db,request.cookies.get(access.COOKIE))
        if a:
            if a["tenant_id"]!=tid:raise HTTPException(404)
            return access.Access(a["csrf"],a)
        if valid_admin(c):return access.Access(csrf)
        if public_only:
            if request.method=="GET":raise HTTPException(303,headers={"Location":"/master/login"})
            raise HTTPException(401,"Войдите в кабинет")
        raise HTTPException(401,"Войдите в кабинет",headers={"WWW-Authenticate":"Basic"})
    def check(token,a=None):
        expected=a.csrf if a else csrf
        if not secrets.compare_digest(token.encode(),expected.encode()):raise HTTPException(403,"Обновите страницу")
    def hidden(a=None):return f'<input type="hidden" name="csrf_token" value="{a.csrf if a else csrf}">'
    previews = {f"/primer{i}":str(i) for i in range(1,5)}
    previews["/primers"]="1"
    @app.middleware("http")
    async def response_headers(request,call_next):
        # A separately exposed app never accepts operator credentials, even if supplied.
        path=request.url.path
        if public_only and not (path in previews or path in ("/","/health","/master","/request","/request/thanks") or path.startswith(("/join/","/master/","/studio/","/demo/"))):
            response=Response(status_code=404)
        elif public_only and request.headers.get("content-length","").isdigit() and int(request.headers["content-length"])>160_000:
            response=Response("Слишком большой запрос",status_code=413)
        else:
            response=await call_next(request)
        response.headers["Cache-Control"]="no-store"
        response.headers["Referrer-Policy"]="no-referrer"
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["X-Frame-Options"]="DENY"
        return response
    def redirect(tid):return RedirectResponse(f"/studio/{tid}",303)
    @app.get("/health")
    def health():return {"status":"ok","db":bool(db.rows("SELECT 1")),"service":"my-admin-public" if public_only else "my-admin-operator"}
    @app.get("/",response_class=HTMLResponse)
    def home(request:Request,c:HTTPBasicCredentials|None=Depends(auth)):
        if public_only:return pilot.landing(request)
        admin(c)
        rows=db.rows("SELECT id,group_id,name,enabled FROM tenants ORDER BY id")
        items="".join(f'<section><a href="/studio/{r["id"]}"><b>{e(r["name"])}</b></a><p>VK {r["group_id"]} · <span class="pill">{e(workers.connection_status(r["id"]) if r["enabled"] else "Отключён")}</span></p></section>' for r in rows)
        drafts=""
        for d in db.rows("SELECT * FROM onboarding ORDER BY id DESC"):
            p=ob.parse_profile(d["profile"])
            label="Тест" if d["kind"]=="test" else "Мастер"
            status="Подключена" if d["tenant_id"] else "Ожидает подключения"
            drafts+=f'<section class="between"><div><b>{e(p.name)}</b><p class="muted">{label} · {status} · {len(p.services)} услуг</p></div><a class="btn secondary" href="/onboarding/{d["id"]}">Открыть анкету</a></section>'
        if drafts:drafts="<h2 style='margin-bottom:12px'>Анкеты</h2>"+drafts
        return page("Клиенты",f'<h1>Клиенты ({len(rows)})</h1><p><a class="btn" href="/master-admin/care">Сопровождение мастеров</a></p><section><h2>Подключить мастера</h2><p>Заполните одну анкету — услуги, цены и рабочие часы перенесутся в кабинет автоматически.</p><div class="row"><a class="btn" href="/master-admin/invites">Пригласить мастера по ссылке</a><a class="btn secondary" href="/onboarding/new">Новая анкета</a><a class="btn secondary" href="/onboarding/new?kind=test">Тестовая анкета</a><a class="btn secondary" href="/onboarding/form">Скачать анкету мастера (HTML)</a></div><form method="post" action="/onboarding/import" enctype="multipart/form-data" style="margin-top:14px">{hidden()}<label>Импорт заполненной анкеты (JSON)<input required type="file" accept=".json,application/json" name="file"></label><button class="secondary">Импортировать</button></form></section>{pilot.operator_summary(db,hidden())}{drafts}{items}<section><details><summary><b>Добавить нового клиента</b></summary><p>Только для нового сообщества. Уже добавленную студию откройте выше.</p><form method="post" action="/studio">{hidden()}<label>Название<input required name="name"></label><label>Числовой ID сообщества VK<input required type="number" min="1" name="group_id"></label><label>Ключ сообщества<input name="token" type="password" autocomplete="off"></label><label>VK ID владельца (0 — пока без уведомлений)<input type="number" min="0" name="owner_id" value="0"></label><label>Часовой пояс<input name="tz" value="Asia/Krasnoyarsk"></label><button>Создать студию</button></form></details></section>')
    def form_error(exc):
        if hasattr(exc,"errors"):
            message="; ".join(".".join(str(x) for x in r["loc"])+": "+r["msg"] for r in exc.errors())
        else:message=str(exc)
        response=page("Проверьте анкету",f'<section><h1>Не удалось сохранить</h1><p>{e(message)}</p><p>Вернитесь назад в браузере и исправьте данные.</p><a href="/">Все студии</a></section>')
        response.status_code=400
        return response
    @app.get("/onboarding/new")
    def new_questionnaire(kind:str="pilot",_=Depends(admin)):
        if kind not in ("pilot","test"):raise HTTPException(400)
        sample=None
        if kind=="test":
            sample=ob.Profile(name="Тестовая студия №2",timezone="Asia/Krasnoyarsk",
                services=[ob.Service(name="Маникюр с покрытием",price=1900,minutes=90),
                          ob.Service(name="Педикюр",price=2400,minutes=90)],
                hours={str(i):[["10:00","19:00"]] for i in range(7)},
                notes="Демонстрационные данные. Запись по предварительной договорённости.")
        return ob.questionnaire(sample,kind=kind,hidden=hidden())
    @app.get("/onboarding/form")
    def offline_questionnaire(_=Depends(admin)):
        return Response(ob.questionnaire(offline=True),media_type="text/html",headers={"Content-Disposition":"attachment; filename=anketa-mastera.html"})
    @app.post("/onboarding")
    def submit_questionnaire(profile_json:str=Form(),kind:str=Form("pilot"),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:did=ob.save(db,ob.parse_profile(profile_json),kind)
        except ValueError as exc:return form_error(exc)
        return RedirectResponse(f"/onboarding/{did}",303)
    @app.post("/onboarding/import")
    async def import_questionnaire(file:UploadFile=File(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:did=ob.save(db,ob.parse_profile(await file.read(100001)),"pilot")
        except ValueError as exc:return form_error(exc)
        return RedirectResponse(f"/onboarding/{did}",303)
    def get_draft(did):
        rows=db.rows("SELECT * FROM onboarding WHERE id=?",(did,))
        if not rows:raise HTTPException(404)
        return rows[0]
    @app.get("/onboarding/{did}")
    def questionnaire_summary(did:int,_=Depends(admin)):
        d=get_draft(did);p=ob.parse_profile(d["profile"])
        services="".join(f'<tr><td>{e(s.name)}</td><td>{s.price} ₽</td><td>{s.minutes} мин</td></tr>' for s in p.services)
        days="".join(f'<li>{ob.DAYS[int(i)]}: {e(", ".join(a+"–"+b for a,b in intervals))}</li>' for i,intervals in sorted(p.hours.items()) if intervals)
        contact=db.rows("SELECT vk_group,vk_profile FROM master_accounts WHERE draft_id=?",(did,))
        hints=contact[0] if contact else {}
        def numeric_hint(value,prefix):
            m=re.fullmatch(r"(?:(?:https?://)?(?:www\.)?vk\.(?:ru|com)/)?(?:"+prefix+r")?(\d{1,18})/?",value)
            return m[1] if m else ""
        group_hint=numeric_hint(hints.get("vk_group",""),"club|public")
        owner_hint=numeric_hint(hints.get("vk_profile",""),"id")
        if d["tenant_id"]:
            connection=f'<p>Студия создана. Для изменения настроек используйте кабинет.</p><a class="btn" href="/studio/{d["tenant_id"]}">Открыть кабинет</a>'
        else:
            connection=f'<section><h2>Подключить группу VK</h2><p>Укажите отдельную группу и ID мастера. Студия создаётся с выключенным ботом: проверьте подключение в кабинете и включите его после проверки.</p><form method="post" action="/onboarding/{did}/connect">{hidden()}<label>Числовой ID группы или ссылка vk.ru/club...<input name="group_id" value="{e(group_hint)}" required></label><label>Числовой VK ID мастера<input name="owner_id" type="number" min="1" value="{e(owner_hint)}" required></label><label>Ключ сообщества (можно добавить в кабинете)<input name="token" type="password" autocomplete="off"></label><button>Создать кабинет студии</button></form></section><a class="btn secondary" href="/onboarding/{did}/edit">Изменить анкету</a>'
        return page("Анкета",f'<div class="site-home"><h1>{e(p.name)}</h1><p class="muted">{"Тестовая анкета" if d["kind"]=="test" else "Анкета мастера"}</p><section><h2>Услуги и цены</h2><table><tr><th>Услуга</th><th>Цена</th><th>Время</th></tr>{services}</table><h2 style="margin-top:18px">Расписание</h2><p>{e(p.timezone)}</p><ul>{days}</ul><h2>База знаний</h2><p style="white-space:pre-wrap">{e(p.faq() or "Пока не заполнена")}</p></section>{master.admin_card(db,did,hidden())}{connection}</div>')
    @app.get("/onboarding/{did}/edit")
    def edit_questionnaire(did:int,_=Depends(admin)):
        d=get_draft(did)
        if d["tenant_id"]:return redirect(d["tenant_id"])
        return ob.questionnaire(ob.parse_profile(d["profile"]),d["kind"],hidden(),did)
    @app.post("/onboarding/{did}/edit")
    def update_questionnaire(did:int,profile_json:str=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token);d=get_draft(did)
        try:ob.save(db,ob.parse_profile(profile_json),d["kind"],did)
        except ValueError as exc:return form_error(exc)
        return RedirectResponse(f"/onboarding/{did}",303)
    @app.post("/onboarding/{did}/connect")
    def connect_questionnaire(did:int,group_id:str=Form(),owner_id:int=Form(),token:str=Form(""),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:tid=ob.connect(db,did,group_id,owner_id,token)
        except ValueError as exc:return form_error(exc)
        return RedirectResponse(f"/studio/{tid}#vk",303)
    @app.post("/studio")
    def create(name:str=Form(),group_id:int=Form(),token:str=Form(""),owner_id:int=Form(0),tz:str=Form("Asia/Krasnoyarsk"),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:tid=db.create(group_id,name,token,owner_id,tz)
        except Exception:raise HTTPException(400,"Проверьте данные и уникальность группы")
        return redirect(tid)
    @app.get("/studio/{tid}",response_class=HTMLResponse)
    def studio(tid:int,week:str="",_=Depends(studio_access)):
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        hand={r["peer"]:r["reason"] for r in db.rows("SELECT peer,reason FROM attention WHERE tenant_id=?",(tid,))}
        for r in db.rows("SELECT peer,until_at FROM handoff WHERE tenant_id=? AND (until_at IS NULL OR until_at>?)",(tid,stamp(utcnow()))):
            hand[r["peer"]]="Вы отвечаете "+("до "+local_label(t,parse_dt(r["until_at"])) if r["until_at"] else "до ручного включения")
        hrows="".join(f'<form class="attention" method="post" action="/studio/{tid}/resume">{hidden(_)}<input type="hidden" name="peer" value="{peer}"><div><a href="{e(dialog_link(t["group_id"],peer))}">Диалог VK {peer}</a> · <a href="/studio/{tid}/dialogs?peer={peer}">Управление</a><br><small>{e(reason)}</small></div><button class="secondary">Обработано / возобновить AI</button></form>' for peer,reason in hand.items())
        stats=db.rows("SELECT count(*) calls,coalesce(sum(input),0) inp,coalesce(sum(output),0) output_tokens,coalesce(sum(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END),0) errors FROM metrics WHERE tenant_id=?",(tid,))[0]
        queue=db.rows("SELECT count(*) n FROM outbox WHERE tenant_id=? AND sent=0",(tid,))[0]["n"]
        incoming=db.rows("SELECT count(*) n FROM inbox WHERE tenant_id=? AND done=0",(tid,))[0]["n"]
        failures=db.rows("SELECT id,event,last_error,received FROM inbox WHERE tenant_id=? AND done=2 ORDER BY id DESC LIMIT 20",(tid,))
        deliveries=db.rows("SELECT id,peer,attempts,last_error FROM outbox WHERE tenant_id=? AND sent=0 AND attempts>0 ORDER BY id LIMIT 20",(tid,))
        incidents=""
        if t["poll_gap_at"]:
            incidents+=f'<div class="notice">VK потерял или не смог разобрать часть событий ({e(t["poll_gap_at"])} UTC). Проверьте сообщения сообщества вручную.<form action="/studio/{tid}/gap-reviewed" method="post">{hidden(_)}<input type="hidden" name="gap_at" value="{e(t["poll_gap_at"])}"><button class="secondary">Проверено</button></form></div>'
        for f in failures:
            try:
                obj=json.loads(f["event"])["object"];msg=obj.get("message",obj)
                link=f'<a href="{e(dialog_link(t["group_id"],msg["peer_id"]))}">Открыть диалог VK</a>'
            except (ValueError,TypeError,KeyError,AttributeError):link=""
            incidents+=f'<div class="notice">Не обработано событие №{f["id"]} · {e(f["last_error"])} · {link}<form action="/studio/{tid}/inbox/{f["id"]}/review" method="post">{hidden(_)}<button class="secondary">Обработано вручную</button></form></div>'
        for d in deliveries:
            incidents+=f'<div class="notice">Не доставлено сообщение №{d["id"]} · попыток: {d["attempts"]} · {e(d["last_error"] or "Ожидает повтор")} · <a href="{e(dialog_link(t["group_id"],d["peer"]))}">Диалог VK</a><form action="/studio/{tid}/outbox/{d["id"]}/review" method="post">{hidden(_)}<label class="checkline"><input name="confirmed" value="1" required type="checkbox">Обработано вручную, прекратить повторы</label><button class="secondary">Подтвердить</button></form></div>'
        for (worker_tid,lane),err in list(workers.lane_errors.items()):
            if worker_tid==tid:incidents+=f'<div class="notice">{e({"process":"Обработка","deliver":"Отправка"}.get(lane,lane))}: {e(err)}. Автоповтор.</div>'
        if workers.supervisor_error:incidents+=f'<div class="notice">Управление службами: {e(workers.supervisor_error)}. Автоповтор.</div>'

        recent=db.rows("SELECT created,model,error,elapsed,input,output FROM metrics WHERE tenant_id=? ORDER BY id DESC LIMIT 10",(tid,))
        diagnostics="".join(f'<tr><td>{e(r["created"])}</td><td>{e(r["model"])}</td><td>{e(r["error"] or "Успех")}</td><td>{r["elapsed"]:.1f} с</td><td>{r["input"] or 0}/{r["output"] or 0}</td></tr>' for r in recent)
        status=master.connection_label(t) if _.master else (workers.connection_status(tid) if t["token"] else "Введите ключ VK") if t["enabled"] else "Бот отключён"
        if _.master:
            incidents=""
            # Master sees business-relevant problems without infrastructure details.
            if t["poll_gap_at"]:incidents+='<p class="notice">Была потеря связи с VK. Проверьте сообщения сообщества.</p>'
            if failures:incidents+=f'<p class="notice">Не обработано сообщений: {len(failures)}. Откройте диалоги VK.</p>'
            if deliveries:incidents+=f'<p class="notice">Есть недоставленные сообщения: {len(deliveries)}. Система повторяет отправку.</p>'
        
        vk_panel="" if _.master else f"""<section id="vk"><div class="sectionhead"><h2>Подключение VK</h2><a href="https://vk.ru/club{t["group_id"]}">Открыть группу ↗</a></div>
        <form method="post" action="/studio/{tid}/vk-settings">{hidden(_)}<label>Ключ VK (пустое поле сохранит прежний)<input name="token" type="password" autocomplete="off" placeholder="{'Ключ сохранён' if t['token'] else 'Введите ключ сообщества'}"></label><label>VK ID владельца<input name="owner_id" type="number" min="0" value="{t["owner_id"]}"></label><label class="checkline"><input type="checkbox" name="enabled" value="1" {"checked" if t["enabled"] else ""}>Бот включён</label><div class="formfoot"><button>Сохранить подключение</button></div></form>
        <form method="post" action="/studio/{tid}/vk-check">{hidden(_)}<label class="checkline"><input type="checkbox" name="configure" value="1">Настроить Long Poll автоматически</label><div class="formfoot"><button class="secondary">Проверить подключение VK</button></div></form></section>"""
        diag_panel="" if _.master else f"""<section><details><summary>Техническая диагностика</summary><p class="muted">Вызовов AI: {stats["calls"]} · ошибок: {stats["errors"]} · токены: {stats["inp"]} / {stats["output_tokens"]} · ожидают обработки: {incoming} · ожидают отправки: {queue}</p><div class="scroll"><table><tr><th>Время UTC</th><th>Модель</th><th>Результат</th><th>Время</th><th>Токены</th></tr>{diagnostics}</table></div></details></section>"""
        hours_options="".join(f'<option value="{i}" {"selected" if i==t["morning_hour"] else ""}>{i:02}:00</option>' for i in range(24))
        notifications=f'''<section id="notifications"><h2>Уведомления</h2><form method="post" action="/studio/{tid}/notifications">{hidden(_)}
            <label class="checkline" style="white-space:normal"><input type="checkbox" name="morning_enabled" value="1" {"checked" if t["morning_enabled"] else ""}>Присылать мастеру расписание на день</label>
            <label>Время отправки ({e(t["timezone"])})<select name="morning_hour">{hours_options}</select></label>
            <label class="checkline" style="white-space:normal"><input type="checkbox" name="reminders_enabled" value="1" {"checked" if t["reminders_enabled"] else ""}>Напоминать клиентам о предстоящей записи</label>
            <p class="muted">Напоминание за сутки или за два часа для поздней записи. Уведомления об изменении записи работают независимо.</p><button>Сохранить настройки</button></form></section>'''
        body=f"""<div class="topline"><div><h1>{e(t["name"])}</h1><small>VK {t["group_id"]} · {e(t["timezone"])}</small></div><div class="row"><span class="pill {'off' if status!='Подключён' else ''}">{e(status)}</span><a class="btn secondary" href="https://vk.ru/im?sel=-{t["group_id"]}">Написать боту ↗</a></div></div>
        <nav class="workspace-nav" aria-label="Разделы кабинета"><a href="/studio/{tid}/day">Сегодня</a><a href="#calendar">Календарь</a><a href="/studio/{tid}/clients">Клиенты</a><a href="/studio/{tid}/waiting">Лист ожидания</a><a href="/studio/{tid}/offers">Акции</a><a href="/studio/{tid}/data.xlsx">Скачать Excel</a><a href="#services">Услуги и цены</a><a href="#hours">Рабочие часы</a><a href="/studio/{tid}/openings">Пост с окошками</a><a href="#knowledge">База знаний</a><a href="#notifications">Уведомления</a>{"" if _.master else '<a href="#vk">Подключение VK</a>'}<a href="#inbox">Диалоги{f' ({len(hand)})' if hand else ''}</a></nav>
        {readiness(db,t)}
        {calendar(db,t,week)}
        <div class="colflow">{services_panel(db,t,hidden(_))}<div>{hours_panel(t,hidden(_))}{care.restore_panel(db,t,hidden(_))}</div></div>
        <div class="colflow"><section id="knowledge"><div class="sectionhead"><h2>База знаний</h2></div><p class="muted">Адрес, как добраться, условия записи и отмены, способы оплаты, частые вопросы. Бот использует этот текст в ответах клиентам.</p>
        <form method="post" action="/studio/{tid}/faq">{hidden(_)}<label>Информация о студии<textarea name="faq" placeholder="Например: работаем по предварительной записи. Адрес...">{e(t["faq"])}</textarea></label><div class="formfoot"><small>Цены берутся из каталога услуг.</small><button>Сохранить знания</button></div></form></section>
        {vk_panel}{notifications}</div>
        <section id="inbox"><div class="sectionhead"><h2>Диалоги, требующие внимания</h2><a class="btn secondary" href="/studio/{tid}/dialogs">История и поиск</a></div>{incidents}{hrows or '<p class="muted">Нет необработанных вопросов.</p>'}</section>
        {diag_panel}"""
        return page(t["name"],body,master=_.master)
    def calendar_studio(tid):
        try:return db.tenant(tid)
        except ValueError:raise HTTPException(404)
    def calendar_page(t,title,body,owner=False):
        return page(title,f'<div class="site-home"><p><a href="/studio/{t["id"]}#calendar">← Календарь · {e(t["name"])}</a></p><section><h1>{e(title)}</h1>{body}</section></div>',master=owner)
    @app.get("/studio/{tid}/openings")
    def openings(tid:int,service_id:int=0,day:str="",_=Depends(studio_access)):
        t=calendar_studio(tid)
        services=db.services(tid)
        title="Пост с окошками"
        if not services:
            return calendar_page(t,title,f'<a href="/studio/{tid}#services">Добавьте доступную услугу</a>',_.master)
        service=next((x for x in services if x["id"]==service_id),None) if service_id else services[0]
        if not service:raise HTTPException(404)
        now=utcnow().astimezone(ZoneInfo(t["timezone"]))
        today=now.date()
        limit=today+timedelta(days=60)
        try:
            date=datetime.strptime(day,"%Y-%m-%d").date() if day else today+timedelta(days=1)
            if not today<=date<=limit:raise ValueError
        except ValueError:raise HTTPException(400,"Выберите дату в пределах ближайших 60 дней")
        options="".join(f'<option value="{x["id"]}" {"selected" if x==service else ""}>{e(x["name"])} · {x["minutes"]} мин.</option>' for x in services)
        body=f"""<form><label>Услуга<select name="service_id">{options}</select></label>
        <label>Дата<input name="day" type="date" required min="{today}" max="{limit}" value="{date}"></label>
        <button>Обновить окошки</button></form>"""
        with db.tx() as c:service["price"]=visit_price(c,tid,service,date.isoformat())
        slots=db.available(tid,service["id"],date.isoformat(),now=now)
        if slots:
            times=" · ".join(datetime.fromisoformat(x).strftime("%H:%M") for x in slots)
            draft=f"""Свободное время на {date:%d.%m}
{service["name"]} · {service["price"]} ₽ · {service["minutes"]} мин.
Начать можно в {times}

Для записи напишите в сообщения сообщества https://vk.ru/im?sel=-{t["group_id"]}"""
            body+=f"""<p>По состоянию на {now:%H:%M} · {e(t["timezone"])}. Перед публикацией обновите время. Пост не бронирует окна.</p>
            <label>Черновик для VK<textarea id="draft">{e(draft)}</textarea></label>
            <button type="button" id="copy">Скопировать текст</button> <span role="status" id="copied"></span>"""
            body+="""
            <script>
            const draft=document.querySelector('#draft'),copy=document.querySelector('#copy'),statusLine=document.querySelector('#copied');
            document.querySelector('form').onchange=()=>{draft.hidden=true;copy.hidden=true;statusLine.textContent='Обновите окошки для новых условий'};
            copy.onclick=async()=>{
              try{await navigator.clipboard.writeText(draft.value);statusLine.textContent='Скопировано'}
              catch{draft.select();statusLine.textContent='Скопируйте выделенный текст'}
            };
            </script>"""
        else:body+='<p class="notice">Нет свободного времени для этой услуги. Выберите другую дату.</p>'
        return calendar_page(t,title,body,_.master)
    def calendar_error(t,exc,owner=False):
        response=calendar_page(t,"Не удалось изменить календарь",f'<p>{e(exc)}</p><p>Вернитесь назад и поправьте данные. Исходные записи сохранены.</p>',owner)
        response.status_code=400
        return response
    @app.get("/studio/{tid}/booking/new")
    def booking_new(tid:int,ref:str="",wid:int=0,clock:str="",_=Depends(studio_access)):
        t=calendar_studio(tid)
        person=None
        if ref:
            with db.tx() as c:person=portable.customers(c,tid).get(ref)
        if ref and not person:raise HTTPException(404)
        name=person["name"] if person else ""
        peer=person["peer"] if person else 0
        prior=person["visits"][0] if person and person["visits"] else None
        repeat=prior["id"] if prior and not peer else 0
        preferred=prior["service_id"] if prior else 0
        start_value=phone_value=""
        hint=""
        if wid:
            waiting=db.rows("SELECT * FROM waiting WHERE tenant_id=? AND id=? AND closed=0",(tid,wid))
            if not waiting or ref:raise HTTPException(404)
            item=waiting[0]
            preferred=item["service_id"]
            name=item["name"]
            start_value=item["wanted"]+"T"+(clock or item["earliest"])
            if re.fullmatch(r"[+0-9() -]{7,48}",item["contact"]):phone_value=item["contact"]
            hint=f'<p>Из листа ожидания · {e(item["contact"])}. Уточните контакт и время. Ожидание закроется после успешной записи.</p>'
        choices="".join(f'<option value="{s["id"]}" {"selected" if s["id"]==preferred else ""}>{e(s["name"])} · {s["price"]} ₽ · {s["minutes"]} мин</option>' for s in db.services(tid))
        return calendar_page(t,"Новая запись",f'<p class="muted">Запись с телефона или личной встречи занимает общий календарь, даже если помощник выключен. Акционная цена применяется по дате визита.</p>{hint}<form method="post" action="/studio/{tid}/booking/new">{hidden(_)}<input type="hidden" name="wid" value="{wid}"><input type="hidden" name="repeat" value="{repeat}"><input type="hidden" name="contact_ref" value="{e(ref) if ref.startswith("c") else ""}"><label>Имя клиента<input name="client_name" value="{e(name)}" maxlength="160"></label><label>Телефон (необязательно)<input name="phone" type="tel" value="{e(phone_value)}" maxlength="48" placeholder="Пусто — оставить прежний"></label><label>VK ID клиента (если известен)<input type="number" min="0" name="peer" value="{peer}"></label><label>Услуга<select name="service_id" required>{choices}</select></label><label>Дата и время ({e(t["timezone"])})<input required type="datetime-local" name="start" value="{e(start_value)}"></label><label class="checkline"><input type="checkbox" name="notify" value="1">Отправить подтверждение в VK (если указан ID)</label><p class="muted">Если указан VK ID, бот также поставит напоминание о записи; без ID запись только в календаре.</p><button>Создать запись</button></form>',_.master)
    @app.post("/studio/{tid}/booking/new")
    def booking_add(tid:int,service_id:int=Form(),start:str=Form(),client_name:str=Form(""),phone:str=Form("",max_length=48),contact_ref:str=Form(""),repeat:int=Form(0),wid:int=Form(0),peer:int=Form(0),notify:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_);t=calendar_studio(tid)
        try:aid=manual.add(db,tid,service_id,start,client_name,peer,notify==1,phone,repeat,wid,contact_ref=contact_ref or None)
        except (ValueError,OverflowError) as exc:return calendar_error(t,exc,_.master)
        return RedirectResponse(f"/studio/{tid}/booking/{aid}",303)
    @app.get("/studio/{tid}/booking/{aid}")
    def booking_detail(tid:int,aid:int,_=Depends(studio_access)):
        t=calendar_studio(tid)
        rows=db.rows("SELECT * FROM appointments WHERE tenant_id=? AND id=?",(tid,aid))
        if not rows:raise HTTPException(404)
        r=rows[0];active=bool(r["active"] and parse_dt(r["start"])>utcnow())
        start=parse_dt(r["start"]).astimezone(ZoneInfo(t["timezone"]))
        customer=e(r["client_name"] or ("VK "+str(r["peer"]) if r["peer"] else "Клиент"))
        link=f'<p><a href="{e(dialog_link(t["group_id"],r["peer"]))}">Открыть диалог VK ↗</a></p>' if r["peer"] else ""
        notify='<label class="checkline"><input name="notify" value="1" type="checkbox">Уведомить клиента в VK</label>' if r["peer"] else ""
        actions=f'<form method="post" action="/studio/{tid}/booking/{aid}/move">{hidden(_)}<label>Новое время<input type="datetime-local" name="start" value="{start:%Y-%m-%dT%H:%M}" required></label>{notify}<button>Перенести запись</button></form><hr><form method="post" action="/studio/{tid}/booking/{aid}/cancel">{hidden(_)}{notify}<label class="checkline"><input type="checkbox" name="confirmed" value="1" required>Подтверждаю отмену</label><button class="secondary">Отменить запись</button></form>' if active else '<p class="muted">Запись завершена или отменена.</p>'
        ref=portable.client_ref(r)
        link+=f'<p><a href="/studio/{tid}/clients/{ref}">Карточка клиента</a> · <a href="/studio/{tid}/booking/new?ref={ref}">Записать снова</a></p>'
        if not active:
            actions=f'<p>{portable.status(r,stamp(utcnow()))}</p>'
            if r["active"] and parse_dt(r["end"])<=utcnow():
                actions+=f"""<form method="post" class="row" action="/studio/{tid}/booking/{aid}/attendance">{hidden(_)}
                <button name="outcome" value="attended">Пришёл</button><button class="secondary" name="outcome" value="missed">Не пришёл</button>
                <button class="quiet" name="outcome" value="">Снять отметку</button></form>"""
        return calendar_page(t,r["service_name"],f'<p><b>{customer}</b> · {r["price"]} ₽</p><p>{e(local_label(t,parse_dt(r["start"])))}</p>{link}{actions}',_.master)
    @app.post("/studio/{tid}/booking/{aid}/move")
    def booking_move(tid:int,aid:int,start:str=Form(),notify:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_);t=calendar_studio(tid)
        try:new_id=manual.change(db,tid,aid,start,notify==1)
        except (ValueError,OverflowError) as exc:return calendar_error(t,exc,_.master)
        return RedirectResponse(f"/studio/{tid}/booking/{new_id}",303)
    @app.post("/studio/{tid}/booking/{aid}/cancel")
    def booking_cancel(tid:int,aid:int,confirmed:int=Form(0),notify:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_);t=calendar_studio(tid)
        if confirmed!=1:raise HTTPException(400,"Подтвердите отмену")
        try:manual.change(db,tid,aid,None,notify==1)
        except ValueError as exc:return calendar_error(t,exc,_.master)
        return RedirectResponse(f"/studio/{tid}#calendar",303)
    @app.get("/studio/{tid}/block/new")
    def block_new(tid:int,_=Depends(studio_access)):
        t=calendar_studio(tid)
        return calendar_page(t,"Закрыть время",f'<p>Перерыв, отпуск или личные дела. Уже существующие записи не отменяются.</p><form method="post" action="/studio/{tid}/block/new">{hidden(_)}<label>Начало<input type="datetime-local" name="start" required></label><label>Конец<input type="datetime-local" name="end" required></label><button>Закрыть время</button></form>',_.master)
    @app.post("/studio/{tid}/block/new")
    def block_add(tid:int,start:str=Form(),end:str=Form(),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_);t=calendar_studio(tid)
        try:manual.close_time(db,tid,start,end)
        except (ValueError,OverflowError) as exc:return calendar_error(t,exc,_.master)
        return RedirectResponse(f"/studio/{tid}#calendar",303)
    @app.get("/studio/{tid}/block/{bid}")
    def block_detail(tid:int,bid:int,_=Depends(studio_access)):
        t=calendar_studio(tid)
        rows=db.rows("SELECT * FROM blocks WHERE tenant_id=? AND id=?",(tid,bid))
        if not rows:raise HTTPException(404)
        r=rows[0]
        return calendar_page(t,"Закрытое время",f'<p>{e(local_label(t,parse_dt(r["start"])))} — {e(local_label(t,parse_dt(r["end"])))}</p><form method="post" action="/studio/{tid}/block/{bid}/open">{hidden(_)}<button>Открыть для записи</button></form>',_.master)
    @app.post("/studio/{tid}/block/{bid}/open")
    def block_open(tid:int,bid:int,csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_);t=calendar_studio(tid)
        try:manual.open_time(db,tid,bid)
        except ValueError as exc:return calendar_error(t,exc,_.master)
        return RedirectResponse(f"/studio/{tid}#calendar",303)
    @app.post("/studio/{tid}/service")
    def service(tid:int,name:str=Form(),price:int=Form(),minutes:int=Form(),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        try:db.service(tid,name,price,minutes)
        except Exception:raise HTTPException(400,"Проверьте название, цену и длительность")
        return RedirectResponse(f"/studio/{tid}#services",303)
    @app.post("/studio/{tid}/service/{sid}")
    def edit_service(tid:int,sid:int,name:str=Form(),price:int=Form(),minutes:int=Form(),active:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        if not name.strip() or price<0 or not 15<=minutes<=720 or active not in (0,1):raise HTTPException(400,"Проверьте услугу")
        try:
            with db.tx(True) as c:
                changed=c.execute("UPDATE services SET name=?,price=?,minutes=?,active=? WHERE id=? AND tenant_id=?",
                                  (name.strip(),price,minutes,active,sid,tid)).rowcount
        except Exception:raise HTTPException(400,"Не удалось сохранить: проверьте название и значения")
        if not changed:raise HTTPException(404)
        return RedirectResponse(f"/studio/{tid}#services",303)
    @app.post("/studio/{tid}/hours")
    async def hours(tid:int,request:Request,_=Depends(studio_access)):
        form=await request.form();check(str(form.get("csrf_token","")),_)
        try:
            if "hours_json" in form:h=json.loads(str(form["hours_json"]))
            else:
                h={}
                for i in range(7):
                    a,b=form.get(f"start{i}"),form.get(f"end{i}")
                    if a or b:h[str(i)]=[str(a),str(b)]
            validate_hours(h)
        except Exception:raise HTTPException(400,"Неправильный интервал")
        with db.tx(True) as c:
            if "previous" in form and c.execute("SELECT hours FROM tenants WHERE id=?",(tid,)).fetchone()["hours"]!=form["previous"]:
                response=page("График изменился",f'<section><h2>График уже изменён в другом окне</h2><a href="/studio/{tid}#hours">Открыть актуальный график</a></section>',master=bool(_.master))
                response.status_code=409
                return response
            c.execute("INSERT INTO schedule_history(tenant_id,saved,hours) SELECT id,?,hours FROM tenants WHERE id=? AND hours<>?",(stamp(utcnow()),tid,json.dumps(h)))
            if not c.execute("UPDATE tenants SET hours=? WHERE id=?",(json.dumps(h),tid)).rowcount:raise HTTPException(404)
        return RedirectResponse(f"/studio/{tid}#hours",303)
    @app.post("/studio/{tid}/faq")
    def update_faq(tid:int,faq:str=Form(""),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        with db.tx(True) as c:
            if not c.execute("UPDATE tenants SET faq=? WHERE id=?",(faq,tid)).rowcount:raise HTTPException(404)
        return RedirectResponse(f"/studio/{tid}#knowledge",303)
    @app.post("/studio/{tid}/notifications")
    def notification_settings(tid:int,morning_hour:int=Form(8),morning_enabled:int=Form(0),reminders_enabled:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        if not 0<=morning_hour<=23 or morning_enabled not in (0,1) or reminders_enabled not in (0,1):raise HTTPException(400,"Проверьте настройки уведомлений")
        with db.tx(True) as c:
            if not c.execute("UPDATE tenants SET morning_hour=?,morning_enabled=?,reminders_enabled=? WHERE id=?",(morning_hour,morning_enabled,reminders_enabled,tid)).rowcount:raise HTTPException(404)
            # Disabling is immediately reflected in queued, not-yet-delivered reminders.
            for enabled,prefix in ((morning_enabled,"morning"),(reminders_enabled,"remind")):
                if not enabled:c.execute("UPDATE outbox SET sent=2,last_error=NULL WHERE tenant_id=? AND sent=0 AND dedup LIKE ?",(tid,prefix+":"+str(tid)+":%"))
        return RedirectResponse(f"/studio/{tid}#notifications",303)
    @app.post("/studio/{tid}/vk-settings")
    def update_vk(tid:int,token:str=Form(""),owner_id:int=Form(0),enabled:int=Form(0),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        if owner_id<0 or enabled not in (0,1):raise HTTPException(400,"Проверьте настройки")
        token=token.strip()
        with db.tx(True) as c:
            c.execute("UPDATE master_accounts SET notification_checked=0 WHERE draft_id IN (SELECT o.id FROM onboarding o JOIN tenants t ON t.id=o.tenant_id WHERE t.id=? AND (t.owner_id<>? OR (?<>'' AND t.token<>?)))",(tid,owner_id,token,token))
            if not c.execute("UPDATE tenants SET last_poll_at=NULL,cursor=CASE WHEN ?<>'' AND token<>? THEN NULL ELSE cursor END,token=CASE WHEN ?='' THEN token ELSE ? END,owner_id=?,enabled=? WHERE id=?",
                 (token,token,token,token,owner_id,enabled,tid)).rowcount:raise HTTPException(404)
        return RedirectResponse(f"/studio/{tid}#vk",303)
    @app.post("/studio/{tid}/settings")
    def settings(tid:int,token:str=Form(""),owner_id:int=Form(0),faq:str=Form(""),enabled:int=Form(0),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        token=token.strip()
        with db.tx(True) as c:
            c.execute("UPDATE master_accounts SET notification_checked=0 WHERE draft_id IN (SELECT o.id FROM onboarding o JOIN tenants t ON t.id=o.tenant_id WHERE t.id=? AND (t.owner_id<>? OR (?<>'' AND t.token<>?)))",(tid,owner_id,token,token))
            c.execute("UPDATE tenants SET last_poll_at=NULL,cursor=CASE WHEN ?<>'' AND token<>? THEN NULL ELSE cursor END,token=CASE WHEN ?='' THEN token ELSE ? END,owner_id=?,faq=?,enabled=? WHERE id=?",(token,token,token,token,owner_id,faq,enabled,tid))
        return redirect(tid)
    @app.post("/studio/{tid}/vk-check",response_class=HTMLResponse)
    def vk_check(tid:int,csrf_token:str=Form(),configure:int=Form(0),_=Depends(admin)):
        check(csrf_token)
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        result=diagnose(t,bool(configure))
        return page("Проверка VK",f'<p><a href="/studio/{tid}">← Назад к студии</a></p><section><h1>Проверка подключения</h1>'+''.join(f'<p>{e(line)}</p>' for line in result)+'</section>')
    @app.get("/studio/{tid}/dialogs",response_class=HTMLResponse)
    def dialogs(tid:int,q:str="",peer:int|None=None,_=Depends(studio_access)):
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        if peer is not None:
            rows=db.rows("SELECT id,peer,role,content FROM history WHERE tenant_id=? AND peer=? ORDER BY id DESC LIMIT 100",(tid,peer))
        else:rows=db.search_history(tid,q)
        labels={"suppressed":"Автоответ снят с отправки","user":"Клиент","assistant":"Бот клиенту","owner_user":"Мастер","owner_assistant":"Бот мастеру","manual":"Ручной ответ мастера"}
        items="".join(f'<section><small>{e(labels.get(r["role"],r["role"]))} · VK {r["peer"]} · # {r["id"]}</small><p style="white-space:pre-wrap">{e(r["content"])}</p><a href="{e(dialog_link(t["group_id"],r["peer"]))}">Открыть VK</a> · <a href="/studio/{tid}/dialogs?peer={r["peer"]}">История диалога</a></section>' for r in rows)
        control=""
        if peer and rows:
            pause=db.rows("SELECT until_at FROM handoff WHERE tenant_id=? AND peer=? AND (until_at IS NULL OR until_at>?)",(tid,peer,stamp(utcnow())))
            state="Автоответы разрешены"
            if pause:
                until=pause[0]["until_at"]
                state="Вы отвечаете "+("до "+local_label(t,parse_dt(until)) if until else "до ручного включения")
            control=f"""<section><h2>{state}</h2><p>После вашего ответа от имени группы помощник молчит минимум 30 минут. Нужны события исходящих сообщений VK. После паузы он отвечает только на новые вопросы.</p>
            <form class="row" method="post" action="/studio/{tid}/pause">{hidden(_)}<input type="hidden" name="peer" value="{peer}">
            <button name="minutes" value="30">Я отвечу сама · 30 мин</button><button class="secondary" name="minutes" value="120">2 часа</button>
            <button class="secondary" name="minutes" value="0">До моего включения</button></form>"""
            if pause:control+=f'<form method="post" action="/studio/{tid}/resume">{hidden(_)}<input type="hidden" name="peer" value="{peer}"><button>Вернуть помощника</button></form>'
            control+="</section>"
        if not _.master and peer and rows:control+=f'<p><a class="btn secondary" href="/master-admin/review/{tid}?peer={peer}">Сверить с прайсом и расписанием</a></p>'
        return page("Диалоги",f'<p><a href="/studio/{tid}">← Назад к студии</a></p><h1>Диалоги</h1><section><form method="get" action="/studio/{tid}/dialogs"><label>Фрагмент сообщения или VK ID<input name="q" value="{e(q)}" placeholder="Например: маникюр"></label><button>Найти</button></form><a href="/studio/{tid}/dialogs">Все последние сообщения</a></section>'+control+ (items or '<section>Ничего не найдено.</section>'),master=_.master)
    @app.post("/studio/{tid}/gap-reviewed")
    def gap_reviewed(tid:int,gap_at:str=Form(),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        with db.tx(True) as c:c.execute("UPDATE tenants SET poll_gap_at=NULL WHERE id=? AND poll_gap_at=?",(tid,gap_at))
        return RedirectResponse(f"/studio/{tid}#inbox",303)
    @app.post("/studio/{tid}/inbox/{eid}/review")
    def inbox_reviewed(tid:int,eid:int,csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        with db.tx(True) as c:
            if not c.execute("UPDATE inbox SET done=3 WHERE tenant_id=? AND id=? AND done=2",(tid,eid)).rowcount:raise HTTPException(404)
        return RedirectResponse(f"/studio/{tid}#inbox",303)
    @app.post("/studio/{tid}/outbox/{eid}/review")
    def outbox_reviewed(tid:int,eid:int,confirmed:int=Form(0),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        if confirmed!=1:raise HTTPException(400,"Подтвердите ручную обработку")
        with db.tx(True) as c:
            if not c.execute("UPDATE outbox SET sent=2 WHERE tenant_id=? AND id=? AND sent=0 AND attempts>0 AND retry_at>?",(tid,eid,stamp(utcnow()))).rowcount:raise HTTPException(409,"Сообщение уже отправлено или повторяется. Обновите страницу.")
        return RedirectResponse(f"/studio/{tid}#inbox",303)
    @app.post("/studio/{tid}/pause")
    def take_over(tid:int,peer:int=Form(),minutes:int=Form(),csrf_token:str=Form(),_=Depends(studio_access)):
        from .takeover import pause
        check(csrf_token,_)
        if minutes not in (0,30,120):raise HTTPException(400)
        with db.tx(True) as c:
            if not c.execute("SELECT 1 FROM history WHERE tenant_id=? AND peer=?",(tid,peer)).fetchone():raise HTTPException(404)
            pause(db,c,tid,peer,minutes)
        return RedirectResponse(f"/studio/{tid}/dialogs?peer={peer}",303)
    @app.post("/studio/{tid}/resume")
    def resume(tid:int,peer:int=Form(),csrf_token:str=Form(),_=Depends(studio_access)):
        check(csrf_token,_)
        with db.tx(True) as c:
            c.execute("DELETE FROM handoff WHERE tenant_id=? AND peer=?",(tid,peer))
            c.execute("DELETE FROM attention WHERE tenant_id=? AND peer=?",(tid,peer))
        return redirect(tid)
    if public_only:
        from . import demo
        demo.install(app)
        from pathlib import Path
        @app.get("/demo/hands.webp")
        def cover_photo():
            from fastapi.responses import FileResponse
            return FileResponse(Path(__file__).with_name("hands.webp"),media_type="image/webp")
        preview=Path(__file__).with_name("primer.html").read_text(encoding="utf-8")
        def primer(request:Request):
            variant=previews[request.url.path]
            return HTMLResponse(preview.replace('data-style="1"',f'data-style="{variant}"',1),
                                headers={"X-Robots-Tag":"noindex, nofollow"})
        for path in previews:
            app.add_api_route(path,primer,methods=["GET"],include_in_schema=False)
    from . import care
    care.install(app,db,admin,studio_access,check,hidden)
    desk.install(app,db,studio_access,check,hidden,calendar_studio,calendar_page)
    master.install_routes(app,db,admin,check,hidden,public_only)
    return app

def create_public_app():
    return create_app(start_workers=False,public_only=True)
