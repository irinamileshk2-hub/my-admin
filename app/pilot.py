"""Small pilot funnel, private feedback and measured value; no model calls."""
from datetime import timedelta
import secrets
from zoneinfo import ZoneInfo
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import access
from .store import stamp, utcnow, parse_dt
from .ui import e, page

LEAD_COOKIE="myadmin_lead"
FEEDBACK_TYPES={"problem":"Проблема","idea":"Предложение","review":"Отзыв"}
LEAD_STATUS={"new":"Новая","contacted":"Связались","closed":"Закрыта"}
SPECIALTIES=("Маникюр / педикюр","Ресницы / брови","Парикмахерские услуги","Косметология","Другое")

def vk_link(value):
    if not value:return ""
    # Values are validated before storage, but never trust stored input as a URL.
    try:clean=access.validate_vk(value,True)
    except ValueError:return e(value)
    path=clean.rstrip("/").rsplit("/",1)[-1]
    if path.isdecimal():path="id"+path
    return f'<a href="https://vk.ru/{e(path)}" target="_blank" rel="noopener noreferrer">{e(clean)} ↗</a>'

def landing(request,success=False):
    token=request.cookies.get(LEAD_COOKIE,"")
    if not access.TOKEN_RE.fullmatch(token):token=access.secret()
    options="".join(f'<option>{e(name)}</option>' for name in SPECIALTIES)
    form=f'''<section id="request" class="lead-form"><h2>Попробовать у себя</h2><p>Оставьте заявку. Мы свяжемся с вами в VK, настроим помощника под ваши услуги и покажем, как им пользоваться.</p>
      <form method="post" action="/request"><input type="hidden" name="csrf_token" value="{e(token)}">
      <label>Как к вам обращаться<input name="name" required maxlength="100" autocomplete="given-name"></label>
      <label>Чем вы занимаетесь<select name="specialty">{options}</select></label>
      <label>Ваша личная страница VK<input name="vk_profile" required maxlength="160" placeholder="https://vk.ru/id…"></label>
      <label>Группа VK (если есть)<input name="vk_group" maxlength="160" placeholder="https://vk.ru/club…"></label>
      <div hidden><label>Сайт<input name="website" tabindex="-1" autocomplete="off"></label></div>
      <p class="muted">Указанные контакты нужны только для связи по заявке. Никаких платежей и банковских данных.</p>
      <button>Оставить заявку</button></form></section>'''
    if success:form='<section id="request"><h2>Заявка принята</h2><p>Мы свяжемся с вами через указанную страницу VK и объясним следующие шаги.</p><a class="btn secondary" href="/">На главную</a></section>'
    body=f'''<style>
      .landing{{max-width:1040px;margin:0 auto}}.landing-hero{{display:grid;grid-template-columns:1.1fr .9fr;gap:32px;align-items:center;background:#e5f0e8;padding:36px;border-radius:20px;margin-bottom:20px}}
      .landing-hero h1{{font-size:clamp(30px,4vw,49px);line-height:1.06;letter-spacing:-1.7px;margin:10px 0 15px}}.landing-hero p{{font-size:17px;line-height:1.55}}.landing-demo{{background:#fff;border:1px solid #d8e4d9;border-radius:17px;padding:16px}}.landing-demo .training-chat{{margin-bottom:0}}.landing-demo .chat-line{{font-size:14px;line-height:1.5}}.landing-grid{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}}.landing-grid section{{margin:0}}.landing-grid h2{{font-size:19px}}.lead-form{{max-width:680px;margin:20px auto}}.landing-cta{{margin-top:20px}}.landing-hero .muted{{font-size:13px}}@media(max-width:710px){{.landing-hero{{grid-template-columns:1fr;padding:20px;gap:20px}}.landing-grid{{grid-template-columns:1fr}}}}
      </style><div class="landing"><div class="landing-hero"><div><p class="muted">Для мастеров красоты с группой VK</p><h1>Пока вы заняты, администратор отвечает клиентам</h1><p>Помощник узнаёт, какая услуга нужна, показывает свободное время и оформляет запись. Вы работаете, а расписание и обращения остаются в одном кабинете.</p><div class="landing-cta row"><a class="btn" href="#request">Попробовать бесплатно</a><a class="btn secondary" href="/master/login">Войти в кабинет</a></div><p class="muted">Пилот: 30 дней после подключения, без автосписаний. Дальнейшие условия обсуждаем до оплаты.</p></div>
      <div class="landing-demo"><b>Как это может выглядеть</b><p class="muted">Учебный пример, не реальная переписка.</p><div class="training-chat"><div class="chat-line">Здравствуйте! Можно завтра на маникюр с покрытием?</div><div class="chat-line out">Да! 10:00 или 14:00. Стоимость 1800 ₽.</div><div class="chat-line">Давайте в 14:00.</div><div class="chat-line out">Подтвердите запись на завтра в 14:00.</div><div class="chat-line">Подтверждаю</div><div class="chat-line out">✓ Запись создана. До встречи!</div></div></div></div>
      <div class="landing-grid"><section><h2>Ваши условия</h2><p>Стоимость и услуги из вашего каталога. Свободное время из вашего расписания.</p></section><section><h2>Записи в календаре</h2><p>Можно записать клиента вручную, перенести запись или освободить время.</p></section><section><h2>Вы на связи</h2><p>Уведомления о записи; если помощник не знает ответа, передаёт вопрос мастеру.</p></section></div>
      <section style="margin-top:20px"><h2>Как подключиться</h2><div class="steps"><div class="step"><span class="step-index">1</span><div><b>Короткая анкета</b><p>Отметьте услуги, цены и рабочие часы.</p></div></div><div class="step"><span class="step-index">2</span><div><b>Мы подключим вашу группу VK</b><p>С вашей помощью настроим доступ и проверим реальные сообщения.</p></div></div><div class="step"><span class="step-index">3</span><div><b>Пользуйтесь и оцените результат</b><p>В кабинете видны обращения и записи; вы всегда можете ответить сами.</p></div></div></div></section>{form}</div>'''
    r=page("Виртуальный администратор для мастеров красоты",body,master=True)
    r.set_cookie(LEAD_COOKIE,token,max_age=1800,secure=True,httponly=True,samesite="lax",path="/")
    return r

def save_lead(db,name,specialty,vk_profile,vk_group):
    name=name.strip()
    if not 1<=len(name)<=100 or specialty not in SPECIALTIES:
        raise ValueError("Проверьте имя и вид услуг")
    profile=access.validate_vk(vk_profile,True)
    group=access.validate_vk(vk_group)
    key=profile.rstrip("/").rsplit("/",1)[-1].casefold()
    if key.isdecimal():key="id"+key
    with db.tx(True) as c:
        if c.execute("SELECT 1 FROM pilot_leads WHERE contact_key=? AND status<>'closed'",(key,)).fetchone():return
        c.execute("INSERT INTO pilot_leads(name,specialty,vk_profile,vk_group,contact_key,created) VALUES(?,?,?,?,?,?)",
                  (name,specialty,profile,group,key,stamp(utcnow())))

def stats(db,tid,days=30,now=None):
    """Count period-dated data; never equate appointments with actual revenue."""
    since=stamp((now or utcnow())-timedelta(days=days))
    client=db.rows("""SELECT count(*) n, count(DISTINCT peer) peers FROM history
                      WHERE tenant_id=? AND role='user' AND created>=?""",(tid,since))[0]
    delivered=db.rows("""SELECT count(*) n FROM outbox WHERE tenant_id=? AND sent=1
                      AND queued>=? AND dedup LIKE ? AND peer<>(SELECT owner_id FROM tenants WHERE id=?)""",(tid,since,f"reply:{tid}:%",tid))[0]["n"]
    appts=db.rows("""SELECT count(*) n,coalesce(sum(price),0) amount FROM appointments
                    WHERE tenant_id=? AND created>=? AND active=1""",(tid,since))[0]
    needs=db.rows("SELECT count(*) n FROM attention WHERE tenant_id=?",(tid,))[0]["n"]
    return {"messages":client["n"],"peers":client["peers"],"delivered":delivered,"appointments":appts["n"],
            "amount":appts["amount"],"attention":needs}

def trial_text(account,t=None):
    if not account.get("trial_started"):return "Ожидает начала пилота"
    tz=ZoneInfo(t["timezone"]) if t else ZoneInfo("Asia/Krasnoyarsk")
    start=parse_dt(account["trial_started"]).astimezone(tz).date()
    end=start+timedelta(days=30)
    remaining=(end-utcnow().astimezone(tz).date()).days
    return f"Пилот до {end:%d.%m.%Y} · осталось {remaining} дн." if remaining>0 else "Пробный период завершён — обсуждаем дальнейшие условия"

def start_trial(db,did,now=None):
    # Only enabled, reachable studio with an actual tested owner notification can start.
    from .master import connection_label
    with db.tx(True) as c:
        a=c.execute("SELECT a.id,a.active,a.trial_started,a.notification_checked,o.kind,o.tenant_id FROM master_accounts a JOIN onboarding o ON o.id=a.draft_id WHERE a.draft_id=?",(did,)).fetchone()
        if not a or not a["active"] or a["kind"]!="pilot" or not a["tenant_id"]:raise ValueError("Не подключён реальный мастер")
        if a["trial_started"]:return
        t=dict(c.execute("SELECT * FROM tenants WHERE id=?",(a["tenant_id"],)).fetchone())
        if connection_label(t)!="Подключён" or not a["notification_checked"]:raise ValueError("Сначала проверьте VK и получение уведомления владельцем")
        c.execute("UPDATE master_accounts SET trial_started=? WHERE id=?",(stamp(now or utcnow()),a["id"]))

def operator_summary(db,hidden):
    new=db.rows("SELECT count(*) n FROM pilot_leads WHERE status='new'")[0]["n"]
    feedback=db.rows("SELECT count(*) n FROM pilot_feedback WHERE resolved=0")[0]["n"]
    return f'<section><h2>Первые клиенты</h2><div class="row"><a class="btn secondary" href="/master-admin/leads">Заявки на подключение ({new})</a><a class="btn secondary" href="/master-admin/feedback">Отзывы и проблемы ({feedback})</a><a class="btn secondary" href="/master-admin/pilots">Пробные подключения</a></div></section>'

def install_routes(app,db,admin,owner,check,hidden,public_only):
    rate=access.RateLimit()
    if public_only:
        @app.post("/request")
        def request_join(request:Request,name:str=Form(),specialty:str=Form(),vk_profile:str=Form(),vk_group:str=Form(""),csrf_token:str=Form(),website:str=Form("")):
            cookie=request.cookies.get(LEAD_COOKIE,"")
            if not access.TOKEN_RE.fullmatch(cookie) or not secrets.compare_digest(cookie.encode(),csrf_token.encode()):raise HTTPException(403,"Обновите страницу")
            if not rate.allow(request.client.host if request.client else "unknown"):raise HTTPException(429,"Попробуйте позже")
            if not website:
                try:save_lead(db,name,specialty,vk_profile,vk_group)
                except ValueError as exc:
                    r=page("Проверьте заявку",f'<section><h1>Проверьте заявку</h1><p>{e(exc)}</p><a class="btn secondary" href="/#request">Вернуться к форме</a></section>',master=True);r.status_code=400;return r
            return RedirectResponse("/request/thanks#request",303)
        @app.get("/request/thanks")
        def thanks(request:Request):return landing(request,True)

    @app.get("/master-admin/pilots")
    def pilots(_=Depends(admin)):
        from .master import connection_label, LESSONS
        from .onboarding import parse_profile
        items=[]
        for r in db.rows("""SELECT a.id,a.draft_id,a.active,a.trial_started,a.notification_checked,a.training_step,o.profile,o.kind,o.tenant_id FROM master_accounts a
          JOIN onboarding o ON o.id=a.draft_id WHERE o.kind='pilot'
          ORDER BY CASE WHEN a.trial_started IS NULL THEN 1 ELSE 0 END,a.trial_started,a.id DESC LIMIT 100"""):
            t=db.tenant(r["tenant_id"]) if r["tenant_id"] else None
            name=t["name"] if t else parse_profile(r["profile"]).name
            status=connection_label(t) if r["active"] else "Доступ мастера закрыт"
            items.append(f'<section class="between"><div><h2>{e(name)}</h2><p>{e(trial_text(r,t))} · {e(status)}</p><p class="muted">{"Уведомление проверено" if r["notification_checked"] else "Уведомление ещё не проверено"} · обучение {r["training_step"]}/{len(LESSONS)}</p></div><a class="btn secondary" href="/onboarding/{r["draft_id"]}">Открыть</a></section>')
        return page("Пробные подключения",'<div class="master-intro"><h1>Пробные подключения</h1><p>Ближайшие окончания пробных периодов выше. Окончание не отключает бота автоматически.</p>'+("".join(items) or "<p>Мастеров пока нет.</p>")+'</div>')
    @app.get("/master-admin/leads")
    def leads(_=Depends(admin)):
        cards=""
        for r in db.rows("SELECT * FROM pilot_leads ORDER BY CASE WHEN status='new' THEN 0 WHEN status='contacted' THEN 1 ELSE 2 END,id DESC LIMIT 100"):
            options="".join(f'<option value="{s}" {"selected" if s==r["status"] else ""}>{label}</option>' for s,label in LEAD_STATUS.items())
            cards+=f'''<section><h2>{e(r["name"])}</h2><p>{e(r["specialty"])} · {e(r["created"][:10])}</p><p>Личная страница: {vk_link(r["vk_profile"])}<br>Группа: {vk_link(r["vk_group"]) or "нет"}</p>
            <form method="post" action="/master-admin/leads/{r["id"]}">{hidden()}<label>Состояние<select name="status">{options}</select></label><button class="secondary">Сохранить состояние</button></form>
            <form method="post" action="/master-admin/invites" style="margin-top:10px">{hidden()}<input type="hidden" name="kind" value="pilot"><input type="hidden" name="label" value="{e(r["name"])}"><button>Создать приглашение</button></form></section>'''
        return page("Заявки",f'<div class="master-intro"><h1>Заявки на подключение</h1>{cards or "<p>Новых заявок пока нет.</p>"}</div>')
    @app.post("/master-admin/leads/{lid}")
    def lead_update(lid:int,status:str=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        if status not in LEAD_STATUS:raise HTTPException(400)
        with db.tx(True) as c:
            if not c.execute("UPDATE pilot_leads SET status=? WHERE id=?",(status,lid)).rowcount:raise HTTPException(404)
        return RedirectResponse("/master-admin/leads",303)
    @app.get("/master-admin/feedback")
    def feedback_list(_=Depends(admin)):
        cards=""
        for r in db.rows("""SELECT f.*,a.draft_id,o.kind FROM pilot_feedback f JOIN master_accounts a ON a.id=f.account_id
             JOIN onboarding o ON o.id=a.draft_id ORDER BY f.resolved,f.id DESC LIMIT 100"""):
            cards+=f'''<section><div class="sectionhead"><h2>{e(FEEDBACK_TYPES[r["kind"]])}</h2><span class="pill">{'Решено' if r["resolved"] else 'Новый'}</span></div><p class="muted">{e(r["created"][:10])} · <a href="/onboarding/{r["draft_id"]}">Анкета мастера</a></p><p style="white-space:pre-wrap">{e(r["body"])}</p><form method="post" action="/master-admin/feedback/{r["id"]}">{hidden()}<button class="secondary" name="resolved" value="{0 if r["resolved"] else 1}">{'Вернуть в работу' if r["resolved"] else 'Отметить решённым'}</button></form></section>'''
        return page("Отзывы мастеров",f'<div class="master-intro"><h1>Отзывы и проблемы</h1>{cards or "<p>Отзывов пока нет.</p>"}</div>')
    @app.post("/master-admin/feedback/{fid}")
    def feedback_update(fid:int,resolved:int=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        if resolved not in (0,1):raise HTTPException(400)
        with db.tx(True) as c:
            if not c.execute("UPDATE pilot_feedback SET resolved=? WHERE id=?",(resolved,fid)).rowcount:raise HTTPException(404)
        return RedirectResponse("/master-admin/feedback",303)
    @app.post("/master-admin/{did}/start-trial")
    def trial_start(did:int,confirmed:int=Form(0),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        if confirmed!=1:raise HTTPException(400,"Подтвердите тест реального диалога с клиентом")
        try:start_trial(db,did)
        except ValueError as exc:raise HTTPException(409,str(exc))
        return RedirectResponse(f"/onboarding/{did}",303)
    @app.get("/master/feedback")
    def feedback_form(a=Depends(owner)):
        options="".join(f'<option value="{k}">{label}</option>' for k,label in FEEDBACK_TYPES.items())
        cards="".join(f'<section><b>{e(FEEDBACK_TYPES[r["kind"]])} · {e(r["created"][:10])}</b><p style="white-space:pre-wrap">{e(r["body"])}</p><small>{"Решено" if r["resolved"] else "Передано в работу"}</small></section>'
              for r in db.rows("SELECT * FROM pilot_feedback WHERE account_id=? ORDER BY id DESC LIMIT 30",(a.account["id"],)))
        return page("Обратная связь",f'''<div class="master-intro"><p><a href="/master">← Мой кабинет</a></p><section><h1>Что улучшить?</h1><p>Если что-то пошло не так, напишите нам. Не нужно искать технические журналы.</p><form method="post" action="/master/feedback">{hidden(a)}<label>Тип<select name="kind">{options}</select></label><label>Ваше сообщение<textarea name="body" required maxlength="4000" placeholder="Например, не получилось перенести запись"></textarea></label><button>Отправить</button></form></section>{cards}</div>''',master=True)
    @app.post("/master/feedback")
    def feedback_submit(kind:str=Form(),body:str=Form(),csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a);body=body.strip()
        if kind not in FEEDBACK_TYPES or not 1<=len(body)<=4000:raise HTTPException(400,"Проверьте сообщение")
        with db.tx(True) as c:
            if not c.execute("SELECT 1 FROM pilot_feedback WHERE account_id=? AND kind=? AND body=? AND created>=?",(a.account["id"],kind,body,stamp(utcnow()-timedelta(minutes=5)))).fetchone():
                c.execute("INSERT INTO pilot_feedback(account_id,kind,body,created) VALUES(?,?,?,?)",(a.account["id"],kind,body,stamp(utcnow())))
        return RedirectResponse("/master/feedback",303)
    @app.get("/master/results")
    def results(days:int=30,a=Depends(owner)):
        if days not in (7,30):raise HTTPException(400)
        tid=a.account["tenant_id"]
        if not tid:return RedirectResponse("/master",303)
        v=stats(db,tid,days)
        items=[("Сообщений клиентов",v["messages"]),("Разных клиентов",v["peers"]),("Ответов клиентам доставлено",v["delivered"]),("Действующих записей, созданных за период",v["appointments"]),("Стоимость этих записей",f'{v["amount"]:,}'.replace(","," ")+" ₽"),("Сейчас требуют внимания",v["attention"])]
        cards="".join(f'<section><p class="muted">{e(label)}</p><h2 style="font-size:28px">{e(value)}</h2></section>' for label,value in items)
        return page("Результаты",f'''<div class="master-intro"><p><a href="/master">← Мой кабинет</a></p><h1>Как работает администратор</h1><div class="row"><a class="btn secondary" href="?days=7">7 дней</a><a class="btn secondary" href="?days=30">30 дней</a><b>Выбрано: {days} дней</b></div><div class="colflow" style="margin-top:14px">{cards}</div><p class="muted">Стоимость записей — не полученная выручка, включает ручные записи и неотменённые визиты. Старые сообщения без отметки времени не учитываются. Для демогруппы возможны тестовые данные.</p><a href="/master/feedback">Рассказать о результате</a></div>''',master=True)
