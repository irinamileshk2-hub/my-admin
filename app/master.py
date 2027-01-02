"""Owner onboarding, account routes and a no-cost interactive practice guide."""
from datetime import timedelta
import os
import secrets
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from . import access, onboarding as ob, pilot
from .store import stamp, utcnow, parse_dt
from .ui import e, page

LESSONS=[
    ("Запись через VK",
     "Клиент пишет: «Здравствуйте! Можно завтра на маникюр?»",
     "Администратор показывает свободное время. Клиент выбирает 14:00.",
     [("confirm","Попросить подтвердить дату, услугу и цену"),("promise","Сразу сообщить, что запись создана")],
     "confirm","Запись создаётся только после подтверждения. В календаре она появляется автоматически."),
    ("Клиент записался по телефону",
     "Клиент: «Запишите меня на пятницу в 12:00». Вы договорились лично.",
     "У бота нет доступа к телефонному разговору.",
     [("memory","Запомнить договорённость, вечером внести в блокнот"),("add","Открыть календарь → + Запись → сохранить услугу и время")],
     "add","Не забудьте внести запись сразу: бот увидит занятое время и не предложит его другому клиенту."),
    ("Нужно освободить полдня",
     "Завтра с 12 до 14 вы не принимаете клиентов.",
     "В этот интервал пока никто не записан.",
     [("faq","Написать об этом только в базе знаний"),("block","Закрыть время в календаре")],
     "block","Закрытый интервал недоступен для записи. Нажмите на него, чтобы снова открыть время."),
    ("Нестандартный вопрос",
     "Клиент прислал фото сложного дизайна и просит оценить работу.",
     "Администратор передал вопрос вам.",
     [("reply","Открыть диалог VK и ответить клиенту от имени группы"),("ignore","Не отвечать, бот обязательно решит всё сам")],
     "reply","Неизвестные детали лучше уточнить лично. При включённых событиях исходящих сообщений VK помощник сделает паузу на 30 минут. У неё есть ручное управление в истории диалога.")
]

def connection_label(t):
    if not t:return "Ожидает подключения"
    if not t["enabled"]:return "Бот пока выключен"
    if not t["token"]:return "Ожидает настройки VK"
    if t.get("last_poll_at") and parse_dt(t["last_poll_at"])>utcnow()-timedelta(seconds=45):
        return "Подключён"
    return "Ожидаем свежего ответа VK"

def admin_card(db,did,hidden):
    rows=db.rows("SELECT a.login,a.active,a.vk_group,a.vk_profile,a.training_step,a.trial_started,a.notification_checked,o.kind,o.tenant_id FROM master_accounts a JOIN onboarding o ON o.id=a.draft_id WHERE a.draft_id=?",(did,))
    if rows:
        a=rows[0]
        contact=f'<p>Группа: {e(a["vk_group"] or "не указана")}<br>Личная страница VK: {e(a["vk_profile"] or "не указана")}</p>'
        t=db.tenant(a["tenant_id"]) if a["tenant_id"] else None
        ready= a["kind"]=="pilot" and not a["trial_started"] and t and connection_label(t)=="Подключён" and a["notification_checked"] and a["active"]
        trial=pilot.trial_text(a,t) if a["kind"]=="pilot" else "Тестовый кабинет"
        start=f'<form method="post" action="/master-admin/{did}/start-trial">{hidden}<label class="checkline" style="white-space:normal"><input type="checkbox" name="confirmed" value="1" required>Проверили ответы, запись и отмену с клиентского аккаунта в VK</label><button>Начать 30-дневный пилот</button></form>' if ready else ""
        return f'''<section><h2>Кабинет мастера</h2>{contact}<p>Логин: <b>{e(a["login"])}</b> · {"Доступ открыт" if a["active"] else "Доступ закрыт"} · обучение {a["training_step"]}/{len(LESSONS)}</p><p>{e(trial)} · {"уведомления проверены" if a["notification_checked"] else "уведомления не проверены"}</p>{start}
        <div class="row"><form method="post" action="/master-admin/{did}/reset">{hidden}<button class="secondary">Ссылка восстановления</button></form>
        <form method="post" action="/master-admin/{did}/disable">{hidden}<button class="secondary">Отозвать доступ</button></form></div></section>'''
    return f'<section><h2>Кабинет мастера</h2><p>Пригласите мастера в уже заполненную анкету. Настройки останутся прежними.</p><form method="post" action="/master-admin/{did}/activate">{hidden}<button>Создать ссылку для входа</button></form></section>'

def install_routes(app,db,admin,check,hidden,public_only):
    limiter=access.RateLimit()
    base=access.public_base(os.getenv("PUBLIC_BASE_URL",""))
    def secure(request):return public_only or request.url.scheme=="https"
    def set_session(response,request,raw):
        response.set_cookie(access.COOKIE,raw,max_age=access.SESSION_DAYS*86400,httponly=True,
                            secure=secure(request),samesite="lax",path="/")
        return response
    def form_token(request):
        value=request.cookies.get(access.FORM_COOKIE,"")
        return value if access.TOKEN_RE.fullmatch(value) else access.secret()
    def form_hidden(token):return f'<input type="hidden" name="csrf_token" value="{e(token)}">'
    def guarded(response,request,token):
        response.set_cookie(access.FORM_COOKIE,token,max_age=1800,secure=secure(request),
                            httponly=True,samesite="lax",path="/")
        return response
    def form_check(request,token):
        value=request.cookies.get(access.FORM_COOKIE,"")
        if not access.TOKEN_RE.fullmatch(value) or not secrets.compare_digest(value.encode(),token.encode()):
            raise HTTPException(403,"Обновите форму и попробуйте снова")
        ip=request.client.host if request.client else "unknown"
        if not limiter.allow(ip):raise HTTPException(429,"Слишком много попыток входа. Подождите минуту.")
    def owner(request:Request):
        a=access.session(db,request.cookies.get(access.COOKIE))
        if not a:
            if request.method=="GET":raise HTTPException(303,headers={"Location":"/master/login"})
            raise HTTPException(401,"Войдите в кабинет")
        return access.Access(a["csrf"],a)
    def error_view(title,message,back="/master/login",code=400):
        r=page(title,f'<div class="master-intro"><section><h1>{e(title)}</h1><p>{e(message)}</p><a class="btn secondary" href="{e(back)}">Вернуться</a></section></div>',master=True)
        r.status_code=code;return r
    def password_field():
        return '<label>Придумайте пароль<input type="password" name="password" required minlength="10" maxlength="128" autocomplete="new-password" placeholder="Не менее 10 символов"></label><p class="muted">Логин выдадим после регистрации. Запомните пароль для входа с телефона или другого устройства.</p>'
    def contact_fields(group="",profile="",required=True):
        return f'<label>Ссылка на группу VK (если уже есть)<input name="vk_group" maxlength="160" value="{e(group)}" placeholder="vk.ru/club…"></label><label>Ваша личная страница VK<input name="vk_profile" maxlength="160" {"required" if required else ""} value="{e(profile)}" placeholder="https://vk.ru/id…"></label><p class="muted">Это нужно для подключения и уведомлений. Ключи, пароли VK и коды не требуются.</p>'
    def invitation_result(raw):
        path="/join/"+raw
        url=(base or "http://127.0.0.1:8790")+path
        state="Ссылка откроется через HTTPS после настройки публичного адреса." if not base else "Скопируйте ссылку и отправьте мастеру."
        if not base:state="Пока ссылка локальная: работает через ваш SSH-туннель. Для отправки мастеру нужен публичный HTTPS-адрес."
        return page("Приглашение",f'''<div class="master-intro"><section><h1>Приглашение готово</h1><p>{e(state)}</p>
           <label>Персональная ссылка<input readonly id="invite-url" value="{e(url)}" onclick="this.select()"></label><div class="row"><button type="button" onclick="const i=document.getElementById('invite-url');i.select();if(navigator.clipboard)navigator.clipboard.writeText(i.value).catch(()=>document.execCommand('copy'));else document.execCommand('copy')">Копировать ссылку</button><a class="btn secondary" href="{e(url)}" target="_blank" rel="noreferrer">Открыть анкету</a></div>
           <p class="muted">Ссылка одноразовая. Если потеряли её, создайте новую.</p></section><a href="/master-admin/invites">К списку приглашений</a></div>''')
    @app.get("/master-admin/invites")
    def invites(_=Depends(admin)):
        rows=db.rows("SELECT id,kind,purpose,label,created,expires,used_at,revoked,draft_id FROM master_invites ORDER BY id DESC LIMIT 100")
        cards=""
        for r in rows:
            status="Использована" if r["used_at"] else "Отозвана" if r["revoked"] else "Истекла" if r["expires"]<=stamp(utcnow()) else "Ожидает заполнения"
            link=f'<a href="/onboarding/{r["draft_id"]}">Анкета</a>' if r["draft_id"] else ""
            action=f'<form method="post" action="/master-admin/invites/{r["id"]}/revoke">{hidden()}<button class="secondary">Отозвать</button></form>' if status=="Ожидает заполнения" else ""
            cards+=f'<section class="between"><div><b>{e(r["label"] or ("Тестовое приглашение" if r["kind"]=="test" else "Приглашение мастеру"))}</b><p class="muted">{e(status)} · до {e(r["expires"][:10])} · {link}</p></div>{action}</section>'
        return page("Приглашения",f'''<div class="master-intro"><h1>Пригласить мастера</h1><section><p>Мастер самостоятельно заполнит анкету и создаст пароль. Услуги и расписание перенесутся в его студию после подключения VK.</p>
        <form method="post" action="/master-admin/invites">{hidden()}<label>Кого приглашаем (необязательно)<input name="label" maxlength="160" placeholder="Анна, мастер маникюра"></label>
        <label>Тип<select name="kind"><option value="pilot">Реальный мастер</option><option value="test">Тест</option></select></label><button>Создать персональную ссылку</button></form></section><h2>Приглашения</h2>{cards or "<p>Пока нет приглашений.</p>"}</div>''')
    @app.post("/master-admin/invites")
    def issue_invite(kind:str=Form("pilot"),label:str=Form(""),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:return invitation_result(access.invite(db,kind,label))
        except ValueError as exc:raise HTTPException(400,str(exc))
    @app.post("/master-admin/leads/{lid}/invite")
    def lead_invite(lid:int,csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:return invitation_result(access.invite(db,lead_id=lid))
        except ValueError as exc:return error_view("Приглашение недоступно",str(exc),"/master-admin/leads")

    @app.post("/master-admin/invites/{iid}/revoke")
    def revoke_invite(iid:int,csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        with db.tx(True) as c:c.execute("UPDATE master_invites SET revoked=1 WHERE id=? AND used_at IS NULL",(iid,))
        return RedirectResponse("/master-admin/invites",303)
    @app.post("/master-admin/{did}/activate")
    def activate(did:int,csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:return invitation_result(access.invite(db,draft_id=did,purpose="activate"))
        except ValueError as exc:raise HTTPException(400,str(exc))
    @app.post("/master-admin/{did}/reset")
    def reset(did:int,csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:return invitation_result(access.invite(db,draft_id=did,purpose="reset"))
        except ValueError as exc:raise HTTPException(400,str(exc))
    @app.post("/master-admin/{did}/disable")
    def disable(did:int,csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token);access.disable(db,did)
        return RedirectResponse(f"/onboarding/{did}",303)

    def render_join(request,raw,inv,profile=None,group="",vk_profile="",error=""):
        token=form_token(request);h=form_hidden(token)
        if inv["purpose"]=="new":
            # Same validation and catalog as the operator questionnaire.
            if profile is None and inv["kind"]=="test":
                profile=ob.Profile(name="Тестовая студия",timezone="Asia/Krasnoyarsk",
                  services=[ob.Service(name="Маникюр с покрытием",price=1900,minutes=90)],
                  hours={str(i):[["10:00","19:00"]] for i in range(5)})
            fields=f'<section><h2>6. Подключение и вход</h2>{contact_fields(group,vk_profile)}{password_field()}</section>'
            response=ob.questionnaire(profile,inv["kind"],h,public_action="/join/"+raw,extra_fields=fields,error=error)
        else:
            title="Восстановить доступ" if inv["purpose"]=="reset" else "Создать доступ к кабинету"
            response=page(title,f'<div class="master-intro"><section><h1>{title}</h1><p>Установите пароль для своего кабинета.</p>{f"<p class=notice>{e(error)}</p>" if error else ""}<form action="/join/{raw}" method="post">{h}{password_field()}<button>Продолжить</button></form></section></div>',master=True)
        if error:response.status_code=400
        return guarded(response,request,token)

    @app.get("/join/{raw}")
    def join(request:Request,raw:str):
        inv=access.inspect_invite(db,raw)
        if not inv:return error_view("Приглашение недоступно","Ссылка истекла, отозвана или уже использована. Если кабинет создан, войдите в него.",code=404)
        if inv["lead_id"] and inv["purpose"]=="new":
            leads=db.rows("SELECT vk_group,vk_profile FROM pilot_leads WHERE id=? AND status<>'closed'",(inv["lead_id"],))
            if not leads:return error_view("Заявка закрыта","Запросите новую ссылку",code=404)
            return render_join(request,raw,inv,group=leads[0]["vk_group"],vk_profile=leads[0]["vk_profile"])
        return render_join(request,raw,inv)
    @app.post("/join/{raw}")
    def join_submit(request:Request,raw:str,password:str=Form(),profile_json:str=Form(""),vk_group:str=Form(""),vk_profile:str=Form(""),csrf_token:str=Form()):
        form_check(request,csrf_token)
        inv=access.inspect_invite(db,raw)
        if not inv:return error_view("Приглашение недоступно","Ссылка уже использована или недействительна.",code=404)
        p=None
        try:
            if inv["purpose"]=="new":p=ob.parse_profile(profile_json)
            session=access.redeem(db,raw,password,p,vk_group,vk_profile)
        except ValueError as exc:
            message=str(exc) if not hasattr(exc,"errors") else "Проверьте услуги, цены, время и обязательные поля анкеты."
            return render_join(request,raw,inv,p,vk_group,vk_profile,message)
        response=RedirectResponse("/master",303)
        return set_session(response,request,session)

    @app.get("/master/login")
    def login_view(request:Request):
        if access.session(db,request.cookies.get(access.COOKIE)):return RedirectResponse("/master",303)
        token=form_token(request)
        return guarded(page("Вход",f'''<div class="master-intro"><section><h1>Вход в кабинет мастера</h1><p>Введите логин, который получили после заполнения анкеты.</p><form method="post" action="/master/login">{form_hidden(token)}<label>Логин<input name="login" required maxlength="64" autocomplete="username"></label><label>Пароль<input name="password" type="password" maxlength="128" required autocomplete="current-password"></label><button>Войти</button></form><p class="muted">Забыли пароль? Попросите администратора сервиса сформировать ссылку восстановления.</p></section></div>''',master=True),request,token)
    @app.post("/master/login")
    def login_submit(request:Request,login:str=Form(),password:str=Form(),csrf_token:str=Form()):
        form_check(request,csrf_token)
        raw=access.login(db,login,password)
        if raw:return set_session(RedirectResponse("/master",303),request,raw)
        return error_view("Не удалось войти","Проверьте логин и пароль или обратитесь к администратору сервиса.",code=401)
    @app.post("/master/logout")
    def logout(request:Request,csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a);access.logout(db,request.cookies.get(access.COOKIE))
        response=RedirectResponse("/master/login",303);response.delete_cookie(access.COOKIE,path="/",secure=secure(request),httponly=True,samesite="lax");return response

    @app.get("/master")
    def dashboard(a=Depends(owner)):
        from . import care
        info=a.account;p=ob.parse_profile(info["profile"])
        t=db.tenant(info["tenant_id"]) if info["tenant_id"] else None
        progress=min(len(LESSONS),info["training_step"])
        status=connection_label(t)
        group=info["vk_group"] or "Группа пока не указана"
        trial=pilot.trial_text(info,t) if info["kind"]=="pilot" else "Тестовый кабинет"
        results='<a class="btn secondary" href="/master/results">Мои результаты</a>' if t else ""
        if not t:
            work='<p>Мы получили данные. Администратор свяжется с вами для подключения сообщества VK. Не отправляйте ключи и пароли.</p><a class="btn secondary" href="/master/profile">Проверить / изменить анкету</a>'
        else:
            work=f'<p>Группа VK {t["group_id"]} · {e(status)}</p><div class="row"><a class="btn" href="/studio/{t["id"]}">Открыть мой календарь</a><a class="btn secondary" href="https://vk.ru/club{t["group_id"]}" rel="noreferrer">Открыть VK ↗</a></div>'
        notice=""
        if t and status=="Подключён" and t["owner_id"]:
            notice=f'<form method="post" action="/master/notification">{hidden(a)}<button class="secondary">Отправить пробное уведомление мне в VK</button></form><p class="muted">Сначала напишите в сообщения своей группы с личной страницы. Это проверка доставки, клиентам ничего не отправляется.</p><form method="post" action="/master/notification/verified">{hidden(a)}<button class="secondary">{"✓ Уведомление получено" if info["notification_checked"] else "Я получил(а) уведомление"}</button></form>'
        if not t:next_step="Проверьте прайс и график. Пока мы подключаем группу, можно пройти четыре коротких примера."
        elif status!="Подключён":next_step="Ждём связи с VK. Пока связь не восстановлена, проверьте сообщения группы вручную."
        elif not info["notification_checked"]:next_step="Напишите в свою группу и проверьте, что уведомление приходит в личные сообщения."
        elif info["kind"]=="pilot" and not info["trial_started"]:next_step="Проверьте с нами пробную запись и отмену. После проверки начнутся 30 дней пилота."
        else:next_step="Откройте раздел «Сегодня», чтобы увидеть ближайшую запись."
        shortcuts=f'<section class="row"><a class="btn" href="/studio/{t["id"]}/day">Сегодня</a><a class="btn secondary" href="/studio/{t["id"]}#calendar">Расписание</a><a class="btn secondary" href="/studio/{t["id"]}/openings">Пост с окошками</a><a class="btn secondary" href="/master/results?days=7">Итоги недели</a><a class="btn secondary" href="/studio/{t["id"]}/clients">Клиенты</a><a class="btn secondary" href="/studio/{t["id"]}/data.xlsx">Скачать мои данные · Excel</a></section>' if t else ""
        return page("Мой кабинет",f'''<div class="master-intro"><div class="topline"><div><h1>{e(t["name"] if t else p.name)}</h1><p class="muted">Мой администратор · {e(status)}</p></div><form method="post" action="/master/logout">{hidden(a)}<button class="secondary">Выйти</button></form></div>
          <p class="notice">{next_step}</p>{shortcuts}{care.home(db,t) if t else ""}<section><div class="sectionhead"><h2>Ваш доступ</h2><span class="pill">Кабинет создан</span></div><label>Сохраните логин<input readonly value="{e(info["login"])}" onclick="this.select()"></label><p class="muted">В следующий раз используйте этот логин и пароль, который придумали сами.</p></section>
          <section><h2>Начало работы</h2><div class="steps"><div class="step"><span class="step-index">✓</span><div><b>Анкета заполнена</b><p class="muted">{len(p.services)} услуг · {len([d for d,v in p.hours.items() if v])} рабочих дней</p></div></div>
          <div class="step"><span class="step-index">{"✓" if status=="Подключён" else "2"}</span><div style="flex:1"><b>Подключение VK</b><p>{e(group)}</p>{work}</div></div>
          <div class="step"><span class="step-index">{"✓" if progress==len(LESSONS) else "3"}</span><div style="flex:1"><b>Познакомьтесь с администратором</b><p class="muted">4 коротких примера, без реальных записей и сообщений.</p><div class="progress"><span style="width:{100*progress/len(LESSONS):.0f}%"></span></div><a class="btn secondary" href="/master/learn">{"Повторить подсказки" if progress==len(LESSONS) else "Пройти обучение"}</a></div></div>
          <div class="step"><span class="step-index">{"✓" if info["notification_checked"] else "4"}</span><div style="flex:1"><b>Проверьте уведомления</b><p class="muted">{"Уведомления проверены" if info["notification_checked"] else "Доступно после подключения группы."}</p>{notice}</div></div></div></section>
          <section><h2>Пробное использование</h2><p>{e(trial)}</p><div class="row">{results}<a class="btn secondary" href="/master/feedback">Сообщить о проблеме / оставить отзыв</a></div></section>
          <section><h2>Что бот делает за вас</h2><p>Отвечает о ценах и свободном времени, записывает после подтверждения, переносит и отменяет запись. Вы видите всё в календаре и можете вмешаться в любой диалог.</p><p class="muted">Если не знает ответа или не может выполнить действие, передаёт вопрос вам.</p></section></div>''',master=True)

    @app.get("/master/profile")
    def own_profile(a=Depends(owner)):
        if a.account["tenant_id"]:return RedirectResponse(f'/studio/{a.account["tenant_id"]}',303)
        p=ob.parse_profile(a.account["profile"])
        return ob.questionnaire(p,a.account["kind"],hidden(a),public_action="/master/profile",extra_fields=f'<section><h2>6. Контакты для подключения</h2>{contact_fields(a.account["vk_group"],a.account["vk_profile"])}</section>')
    @app.post("/master/profile")
    def save_profile(profile_json:str=Form(),vk_group:str=Form(""),vk_profile:str=Form(),csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a)
        try:
            p=ob.parse_profile(profile_json);g=access.validate_vk(vk_group);v=access.validate_vk(vk_profile,True)
            with db.tx(True) as c:
                changed=c.execute("UPDATE onboarding SET profile=? WHERE id=? AND tenant_id IS NULL",(p.model_dump_json(),a.account["draft_id"])).rowcount
                if not changed:raise ValueError("Студия уже подключена. Изменяйте услуги в календаре.")
                c.execute("UPDATE master_accounts SET vk_group=?,vk_profile=? WHERE id=?",(g,v,a.account["id"]))
        except ValueError as exc:return error_view("Не удалось сохранить анкету","Проверьте заполнение или откройте подключённый кабинет.",back="/master")
        return RedirectResponse("/master",303)

    def lesson_view(a,wrong=False):
        step=min(a.account["training_step"],len(LESSONS))
        if step==len(LESSONS):
            recap="".join(f'<div class="step"><span class="step-index">✓</span><div><b>{e(title)}</b><p>{e(tip)}</p></div></div>' for title,_,_,_,_,tip in LESSONS)
            return page("Обучение завершено",f'<div class="master-intro"><section><h1>Вы готовы к началу работы!</h1><div class="steps">{recap}</div><p><a class="btn" href="/master">Вернуться в кабинет</a></p></section></div>',master=True)
        title,incoming,situation,options,_,tip=LESSONS[step]
        buttons="".join(f'<button class="secondary" name="choice" value="{e(key)}">{e(text)}</button>' for key,text in options)
        return page("Обучение",f'''<div class="master-intro"><p><a href="/master">← Мой кабинет</a></p><section><div class="progress-label">Практика {step+1} из {len(LESSONS)}</div><div class="progress"><span style="width:{step/len(LESSONS)*100:.0f}%"></span></div><h1>{e(title)}</h1><p class="muted">Учебный пример — реальные сообщения не отправляются, календарь не изменяется.</p><div class="training-chat"><div class="chat-line">{e(incoming)}</div><div class="chat-line out">{e(situation)}</div></div><h2>Как поступить?</h2>{f'<p class="notice">{e(tip)} Попробуйте ещё раз.</p>' if wrong else ""}<form class="option-form" method="post" action="/master/learn">{hidden(a)}<input type="hidden" name="step" value="{step}">{buttons}</form></section></div>''',master=True)
    @app.get("/master/learn")
    def learn(a=Depends(owner)):return lesson_view(a)
    @app.post("/master/learn")
    def learn_step(step:int=Form(),choice:str=Form(),csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a)
        if step!=a.account["training_step"] or not 0<=step<len(LESSONS):return RedirectResponse("/master/learn",303)
        if choice!=LESSONS[step][4]:return lesson_view(a,True)
        with db.tx(True) as c:c.execute("UPDATE master_accounts SET training_step=? WHERE id=? AND training_step=?",(step+1,a.account["id"],step))
        return RedirectResponse("/master/learn",303)

    @app.post("/master/notification")
    def test_notification(csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a);tid=a.account["tenant_id"]
        if not tid:raise HTTPException(409,"Студия ещё не подключена")
        with db.tx(True) as c:
            t=dict(c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone())
            if connection_label(t)!="Подключён" or not t["owner_id"]:raise HTTPException(409,"Сначала подключите VK")
            key=f"master-test:{tid}:{t['owner_id']}:"+utcnow().strftime("%Y%m%d%H%M")
            db.enqueue(c,tid,t["owner_id"],"🔔 Проверка: ваш администратор подключён. Если получили это сообщение, отметьте в кабинете.",dedup=key)
        return RedirectResponse("/master",303)
    @app.post("/master/notification/verified")
    def verified_notification(csrf_token:str=Form(),a=Depends(owner)):
        check(csrf_token,a);tid=a.account["tenant_id"]
        if not tid:raise HTTPException(409)
        with db.tx(True) as c:
            t=c.execute("SELECT owner_id FROM tenants WHERE id=?",(tid,)).fetchone()
            if not t or not c.execute("SELECT 1 FROM outbox WHERE tenant_id=? AND peer=? AND dedup LIKE ? AND sent=1",(tid,t["owner_id"],f"master-test:{tid}:{t['owner_id']}:%")).fetchone():
                raise HTTPException(409,"Пробное уведомление ещё не отправлено")
            c.execute("UPDATE master_accounts SET notification_checked=1 WHERE id=?",(a.account["id"],))
        return RedirectResponse("/master",303)

    pilot.install_routes(app,db,admin,owner,check,hidden,public_only)
