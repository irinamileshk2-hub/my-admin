"""Mobile-friendly operator console, restricted to SSH tunnel for the pilot."""
import html
import json
import os
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from fastapi import FastAPI, Form, HTTPException, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from .store import Store, validate_hours, utcnow, stamp, parse_dt, local_label
from .agent import Agent, dialog_link
from .vk import Workers, diagnose
from .reporter import run as run_reporter

def e(s):return html.escape(str(s),quote=True)
def page(title,body):
    return HTMLResponse(f"""<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
    <title>{e(title)} · Мой администратор</title><style>
    *{{box-sizing:border-box}}body{{font:16px system-ui;color:#242f29;background:#f5f6f3;margin:0}}header{{padding:18px 5%;background:#1d4338;color:white;font-weight:650;letter-spacing:.2px}}main{{max-width:1000px;margin:auto;padding:24px 16px}}a{{color:#1c6c53}}section{{background:white;border:1px solid #dce2db;padding:20px;border-radius:14px;margin-bottom:16px}}h1{{font-size:28px;margin:0 0 20px}}h2{{font-size:19px;margin-top:0}}label{{display:block;margin-top:12px;font-size:14px}}input,textarea,button{{font:inherit;padding:10px 12px;border:1px solid #cbd5cb;border-radius:8px;width:100%;margin:5px 0}}button{{background:#1d674c;color:white;border:0;cursor:pointer}}textarea{{min-height:90px}}table{{width:100%;border-collapse:collapse}}td,th{{text-align:left;padding:9px 5px;border-bottom:1px solid #eee}}small{{color:#68776e}}.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}}.pill{{color:#1d674c;font-weight:600}}.scroll{{overflow:auto}}.row{{display:flex;gap:10px;align-items:center}}.row input{{min-width:0}}a{{overflow-wrap:anywhere}}</style><header>Мой администратор</header><main>{body}</main></html>""")

def create_app(db=None, start_workers=True):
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
    auth=HTTPBasic()
    def admin(c:HTTPBasicCredentials=Depends(auth)):
        password=os.getenv("ADMIN_PASSWORD","")
        if not password or c.username!="admin" or not secrets.compare_digest(c.password.encode(),password.encode()):
            raise HTTPException(401,"Неверный логин или пароль",headers={"WWW-Authenticate":"Basic"})
        return True
    # Cross-origin form protection for HTTP Basic auth: same-origin CSRF token.
    csrf=secrets.token_urlsafe(32)
    def check(token):
        if not secrets.compare_digest(token,csrf):raise HTTPException(403,"Обновите страницу")
    def hidden():return f'<input type="hidden" name="csrf_token" value="{csrf}">'
    def redirect(tid):return RedirectResponse(f"/studio/{tid}",303)
    @app.get("/health")
    def health():return {"status":"ok","db":bool(db.rows("SELECT 1"))}
    @app.get("/",response_class=HTMLResponse)
    def home(_=Depends(admin)):
        rows=db.rows("SELECT id,group_id,name,enabled FROM tenants ORDER BY id")
        items="".join(f'<section><a href="/studio/{r["id"]}"><b>{e(r["name"])}</b></a><p>VK {r["group_id"]} · <span class="pill">{e(workers.status.get(r["id"],"Ожидание" if r["enabled"] else "Отключён"))}</span></p></section>' for r in rows)
        return page("Клиенты",f'<h1>Клиенты ({len(rows)})</h1>{items}<section><details><summary><b>Добавить нового клиента</b></summary><p>Только для нового сообщества. Уже добавленную студию откройте выше.</p><form method="post" action="/studio">{hidden()}<label>Название<input required name="name"></label><label>Числовой ID сообщества VK<input required type="number" min="1" name="group_id"></label><label>Ключ сообщества<input name="token" type="password" autocomplete="off"></label><label>VK ID владельца (0 — пока без уведомлений)<input type="number" min="0" name="owner_id" value="0"></label><label>Часовой пояс<input name="tz" value="Asia/Krasnoyarsk"></label><button>Создать студию</button></form></details></section>')
    @app.post("/studio")
    def create(name:str=Form(),group_id:int=Form(),token:str=Form(""),owner_id:int=Form(0),tz:str=Form("Asia/Krasnoyarsk"),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:tid=db.create(group_id,name,token,owner_id,tz)
        except Exception:raise HTTPException(400,"Проверьте данные и уникальность группы")
        return redirect(tid)
    @app.get("/studio/{tid}",response_class=HTMLResponse)
    def studio(tid:int,_=Depends(admin)):
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        services=db.services(tid)
        srows="".join(f'<tr><td>{e(s["name"])}</td><td>{s["price"]} ₽</td><td>{s["minutes"]} мин.</td></tr>' for s in services)
        bookings=db.rows("SELECT * FROM appointments WHERE tenant_id=? AND active=1 ORDER BY start DESC LIMIT 100",(tid,))
        b_rows="".join(f'<tr><td>{e(local_label(t,parse_dt(b["start"])))}</td><td>{e(b["service_name"])}</td><td>{b["price"]} ₽</td><td>VK {b["peer"]}</td></tr>' for b in bookings)
        hand=db.rows("""SELECT peer,reason FROM attention WHERE tenant_id=?
            UNION ALL SELECT peer,'Ручное обслуживание' AS reason FROM handoff h
            WHERE tenant_id=? AND NOT EXISTS(SELECT 1 FROM attention a WHERE a.tenant_id=h.tenant_id AND a.peer=h.peer)""",(tid,tid))
        hrows="".join(f'<form method="post" action="/studio/{tid}/resume">{hidden()}<input type="hidden" name="peer" value="{h["peer"]}"><a href="{e(dialog_link(t["group_id"],h["peer"]))}">Открыть диалог VK {h["peer"]}</a> · {e(h["reason"])} <button>Обработано / возобновить AI</button></form>' for h in hand)
        days=["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]; hours=json.loads(t["hours"])
        hours_html="".join(f'<label>{day}<div class="row"><input type="time" name="start{i}" value="{e(hours.get(str(i),["",""])[0])}"><input type="time" name="end{i}" value="{e(hours.get(str(i),["",""])[1])}"></div></label>' for i,day in enumerate(days))
        stats=db.rows("SELECT count(*) calls,coalesce(sum(input),0) inp,coalesce(sum(output),0) output_tokens,coalesce(sum(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END),0) errors FROM metrics WHERE tenant_id=?",(tid,))[0]
        queue=db.rows("SELECT count(*) n FROM outbox WHERE tenant_id=? AND sent=0",(tid,))[0]["n"]
        recent=db.rows("SELECT created,model,error,elapsed,input,output FROM metrics WHERE tenant_id=? ORDER BY id DESC LIMIT 10",(tid,))
        diagnostics="".join(f'<tr><td>{e(r["created"])}</td><td>{e(r["model"])}</td><td>{e(r["error"] or "Успех")}</td><td>{r["elapsed"]:.1f} с</td><td>{r["input"] or 0}/{r["output"] or 0}</td></tr>' for r in recent)
        body=f'''<p><a href="/">← Все клиенты</a></p><h1>{e(t["name"])}</h1>
        <section><b>{e(workers.status.get(tid,"Ожидание подключения" if t["token"] else "Введите ключ VK"))}</b> · VK {t["group_id"]}<p><a href="https://vk.ru/club{t["group_id"]}">Открыть группу</a> · <a href="https://vk.ru/im?sel=-{t["group_id"]}">Написать боту</a></p><form method="post" action="/studio/{tid}/vk-check">{hidden()}<button>Проверить подключение VK</button><label><input style="width:auto" type="checkbox" name="configure" value="1"> Также включить Long Poll и события сообщений автоматически</label></form><p>Вызовов AI: {stats["calls"]} · ошибок: {stats["errors"]} · токены: {stats["inp"]} / {stats["output_tokens"]} · ожидают отправки: {queue}</p></section>
        <section><h2>Последние вызовы AI</h2><div class="scroll"><table><tr><th>Время UTC</th><th>Модель</th><th>Результат</th><th>Время</th><th>Токены</th></tr>{diagnostics}</table></div></section>
        <section><h2>Записи</h2><div class="scroll"><table><tr><th>Время</th><th>Услуга</th><th>Цена</th><th>Клиент</th></tr>{b_rows}</table></div>{'' if bookings else '<p>Записей пока нет.</p>'}</section>
        <div class="grid"><section><h2>Услуги</h2><table>{srows}</table><form method="post" action="/studio/{tid}/service">{hidden()}<label>Название (совпадение обновит цену и длительность)<input name="name" required></label><label>Цена, ₽<input name="price" type="number" min="0" required></label><label>Длительность, мин.<input name="minutes" type="number" min="15" max="720" value="90"></label><button>Сохранить услугу</button></form></section>
        <section><h2>Расписание</h2><form method="post" action="/studio/{tid}/hours">{hidden()}<small>Пустые интервалы — выходные</small>{hours_html}<button>Сохранить</button></form></section></div>
        <section><h2>Подключение VK и база знаний</h2><form method="post" action="/studio/{tid}/settings">{hidden()}<label>Ключ VK (оставьте пустым, чтобы сохранить прежний)<input name="token" type="password" autocomplete="off"></label><label>VK ID владельца<input name="owner_id" type="number" value="{t["owner_id"]}"></label><label>Информация для AI<textarea name="faq">{e(t["faq"])}</textarea></label><label><input style="width:auto" type="checkbox" name="enabled" value="1" {"checked" if t["enabled"] else ""}> Бот включён</label><button>Сохранить</button></form></section>
        <section><h2>Диалоги, требующие внимания</h2>{hrows or "Нет"}<p><a href="/studio/{tid}/dialogs">Поиск по истории диалогов</a></p></section>'''
        return page(t["name"],body)
    @app.post("/studio/{tid}/service")
    def service(tid:int,name:str=Form(),price:int=Form(),minutes:int=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        try:db.service(tid,name,price,minutes)
        except Exception:raise HTTPException(400,"Проверьте название, цену и длительность")
        return redirect(tid)
    @app.post("/studio/{tid}/hours")
    async def hours(tid:int,request:Request,_=Depends(admin)):
        form=await request.form();check(str(form.get("csrf_token","")))
        h={}
        for i in range(7):
            a,b=form.get(f"start{i}"),form.get(f"end{i}")
            if a or b:h[str(i)]=[str(a),str(b)]
        try:validate_hours(h)
        except Exception:raise HTTPException(400,"Неправильный интервал")
        with db.tx(True) as c:c.execute("UPDATE tenants SET hours=? WHERE id=?",(json.dumps(h),tid))
        return redirect(tid)
    @app.post("/studio/{tid}/settings")
    def settings(tid:int,token:str=Form(""),owner_id:int=Form(0),faq:str=Form(""),enabled:int=Form(0),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        token=token.strip()
        with db.tx(True) as c:c.execute("UPDATE tenants SET cursor=CASE WHEN ?<>'' AND token<>? THEN NULL ELSE cursor END,token=CASE WHEN ?='' THEN token ELSE ? END,owner_id=?,faq=?,enabled=? WHERE id=?",(token,token,token,token,owner_id,faq,enabled,tid))
        return redirect(tid)
    @app.post("/studio/{tid}/vk-check",response_class=HTMLResponse)
    def vk_check(tid:int,csrf_token:str=Form(),configure:int=Form(0),_=Depends(admin)):
        check(csrf_token)
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        result=diagnose(t,bool(configure))
        return page("Проверка VK",f'<p><a href="/studio/{tid}">← Назад к студии</a></p><section><h1>Проверка подключения</h1>'+''.join(f'<p>{e(line)}</p>' for line in result)+'</section>')
    @app.get("/studio/{tid}/dialogs",response_class=HTMLResponse)
    def dialogs(tid:int,q:str="",peer:int|None=None,_=Depends(admin)):
        try:t=db.tenant(tid)
        except ValueError:raise HTTPException(404)
        if peer is not None:
            rows=db.rows("SELECT id,peer,role,content FROM history WHERE tenant_id=? AND peer=? ORDER BY id DESC LIMIT 100",(tid,peer))
        else:rows=db.search_history(tid,q)
        labels={"user":"Клиент","assistant":"Бот клиенту","owner_user":"Мастер","owner_assistant":"Бот мастеру"}
        items="".join(f'<section><small>{e(labels.get(r["role"],r["role"]))} · VK {r["peer"]} · # {r["id"]}</small><p style="white-space:pre-wrap">{e(r["content"])}</p><a href="{e(dialog_link(t["group_id"],r["peer"]))}">Открыть VK</a> · <a href="/studio/{tid}/dialogs?peer={r["peer"]}">История диалога</a></section>' for r in rows)
        return page("Диалоги",f'<p><a href="/studio/{tid}">← Назад к студии</a></p><h1>Диалоги</h1><section><form method="get" action="/studio/{tid}/dialogs"><label>Фрагмент сообщения или VK ID<input name="q" value="{e(q)}" placeholder="Например: маникюр"></label><button>Найти</button></form><a href="/studio/{tid}/dialogs">Все последние сообщения</a></section>'+ (items or '<section>Ничего не найдено.</section>'))
    @app.post("/studio/{tid}/resume")
    def resume(tid:int,peer:int=Form(),csrf_token:str=Form(),_=Depends(admin)):
        check(csrf_token)
        with db.tx(True) as c:
            c.execute("DELETE FROM handoff WHERE tenant_id=? AND peer=?",(tid,peer))
            c.execute("DELETE FROM attention WHERE tenant_id=? AND peer=?",(tid,peer))
        return redirect(tid)
    return app
