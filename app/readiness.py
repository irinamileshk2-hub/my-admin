from datetime import timedelta
from .store import stamp, utcnow, work_windows
from zoneinfo import ZoneInfo

def issues(db,t,now):
    tid=t["id"]
    errors=[]
    if not t["enabled"] or not t["token"]:errors.append("Подключите сообщество VK")
    elif not t["last_poll_at"] or t["last_poll_at"]<stamp(now-timedelta(seconds=90)):
        errors.append("Нет свежих событий связи с VK. Проверьте сообщения группы")
    if not t["owner_id"]:errors.append("Укажите получателя уведомлений")
    if not db.services(tid):errors.append("Добавьте хотя бы одну доступную услугу")
    today=now.astimezone(ZoneInfo(t["timezone"])).date()
    if not any(work_windows(t,today+timedelta(days=i)) for i in range(7)):
        errors.append("Укажите рабочие часы")
    before=stamp(now-timedelta(minutes=3))
    if db.rows("SELECT 1 FROM inbox WHERE tenant_id=? AND done=0 AND received<? LIMIT 1",(tid,before)):
        errors.append("Входящее сообщение ждёт обработки больше трёх минут")
    if db.rows("""SELECT 1 FROM outbox o WHERE tenant_id=? AND sent=0 AND queued<?
            AND NOT EXISTS(SELECT 1 FROM handoff h WHERE h.tenant_id=o.tenant_id AND h.peer=o.peer
            AND (until_at IS NULL OR until_at>?) AND o.dedup LIKE ?) LIMIT 1""",(tid,before,stamp(now),"remind:%")):
        errors.append("Есть сообщение без подтверждения отправки больше трёх минут")
    calls=db.rows("SELECT error FROM metrics WHERE tenant_id=? AND created>=? ORDER BY id DESC LIMIT 2",(tid,stamp(now-timedelta(minutes=15))))
    if len(calls)==2 and all(r["error"] for r in calls):errors.append("Два последних запроса к ИИ завершились ошибкой. Проверьте диалоги")
    return errors

def readiness(db,t):
    now=utcnow()
    warnings=issues(db,t,now)
    note='<div class="notice"><b>Требует внимания</b><ul>'+''.join('<li>'+s+'</li>' for s in warnings)+'</ul></div>' if warnings else ''
    tid=t["id"]
    since=stamp(now-timedelta(days=7))
    def count(table,where):
        return db.rows(f"SELECT count(*) n FROM {table} WHERE tenant_id=? AND "+where,(tid,since))[0]["n"]
    replies=count('outbox',"sent=1 AND queued>=? AND dedup LIKE 'reply:%' AND peer<>"+str(int(t["owner_id"] or 0)))
    visits=count('appointments',"active=1 AND imported=0 AND created>=?")
    reminders=count('outbox',"sent=1 AND queued>=? AND dedup LIKE 'remind:%'")
    return note+f"""<section><details><summary>Последние 7 дней · ответов клиентам {replies} · напоминаний {reminders}</summary>
    <p>Новых активных записей с учётом переносов и ручной записи, без импорта — {visits}. Для сообщений учитываем принятые VK, без подтверждения прочтения.</p>
    <p>Перед запуском напишите в группу с другого аккаунта, подтвердите запись, проверьте уведомление и отмените тестовую запись.</p>
    <a href="/studio/{tid}/dialogs">Открыть диалоги</a></details></section>"""

def notify_openings(db,t,now=None):
    """Only notify the owner. No automatic booking or messages to waiting clients."""
    if not t["owner_id"]:return
    now=now or utcnow()
    today=str(now.astimezone(ZoneInfo(t["timezone"])).date())
    tid=t["id"]
    waiting=db.rows("""SELECT w.*,s.name service FROM waiting w JOIN services s
        ON s.id=w.service_id AND w.tenant_id=s.tenant_id
        WHERE w.tenant_id=? AND w.closed=0 AND s.active=1 AND w.wanted>=?
        ORDER BY w.wanted,w.id""",(tid,today))
    cache={}
    for w in waiting:
        k=w["service_id"],w["wanted"]
        if k not in cache:cache[k]=[s[11:16] for s in db.available(tid,*k,now=now)]
        clock=next((v for v in cache[k] if w["earliest"]<=v<=w["latest"]),None)
        if bool(clock)==bool(w["matched"]):continue
        with db.tx(True) as c:
            if not c.execute("UPDATE waiting SET matched=? WHERE tenant_id=? AND id=? AND closed=0 AND matched=?",
                (int(bool(clock)),tid,w["id"],w["matched"])).rowcount:continue
            if clock:
                current=c.execute("SELECT owner_id,enabled FROM tenants WHERE id=?",(tid,)).fetchone()
                if current["enabled"] and current["owner_id"]==t["owner_id"]:
                    db.enqueue(c,tid,t["owner_id"],f'Лист ожидания · {w["name"]}, {w["service"]}. Нашлось время {w["wanted"]} в {clock}. Проверьте доступность в кабинете и свяжитесь с клиентом. Брони пока нет.',
                        dedup=f'opening:{tid}:{w["id"]}:{int(now.timestamp())}')

def check_vk(db):
    import httpx
    from .vk import api
    ready=True
    rows=db.rows("SELECT * FROM tenants WHERE enabled=1 AND token!=''")
    if not rows:
        print("VK_NO_ACTIVE_COMMUNITY")
        return False
    with httpx.Client(timeout=15) as client:
        for t in rows:
            try:
                settings=api(client,t,"groups.getLongPollSettings",group_id=t["group_id"])
                missing=[key for key in ("message_new","message_reply") if settings.get("events",{}).get(key) not in (True,1,"1")]
                if settings.get("is_enabled",settings.get("enabled",True)) in (False,0,"0"):missing.append("long_poll")
                if missing:
                    print("VK_EVENTS_MISSING",t["group_id"],*missing)
                    ready=False
                else:print("VK_EVENTS_OK",t["group_id"])
            except Exception as exc:
                print("VK_EVENTS_UNVERIFIED",t["group_id"],type(exc).__name__)
                ready=False
    return ready

if __name__=="__main__":
    from .store import Store
    raise SystemExit(0 if check_vk(Store.runtime()) else 1)
