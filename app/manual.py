"""Operator calendar actions, independent of VK and LLM. Same transactional calendar."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .store import visit_price, utcnow, stamp, parse_dt, work_windows, collision, local_label

def local_time(value,t):
    dt=datetime.fromisoformat(value)
    if dt.tzinfo is not None or dt.second or dt.microsecond:
        raise ValueError("Укажите дату и время с точностью до минуты")
    return dt.replace(tzinfo=ZoneInfo(t["timezone"]))

def manual_window(t,begin,end):
    # Manual visits may begin between the bot's suggested 30-minute slots.
    return begin>=utcnow() and any(a<=begin and end<=b for a,b in work_windows(t,begin.date()))

def studio(c,tid):
    t=c.execute("SELECT * FROM tenants WHERE id=?",(tid,)).fetchone()
    if not t:raise ValueError("Студия не найдена")
    return t

def add(db,tid,service_id,start,client_name,peer=0,notify=False,phone="",repeat=0,wid=0,*,connection=None,contact_ref=None):
    name=client_name.strip()
    if not name and not peer:raise ValueError("Укажите имя клиента или его VK ID")
    if len(name)>160 or not 0<=peer<2000000000:raise ValueError("Проверьте данные клиента")
    from contextlib import nullcontext
    with (nullcontext(connection) if connection is not None else db.tx(True)) as c:
        t=studio(c,tid)
        origin=None
        if repeat:
            prior=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND id=?",(tid,repeat)).fetchone()
            if not prior or prior["peer"]!=peer:raise ValueError("Проверьте выбранного клиента")
            origin=prior["origin"] or prior["id"]
            contact_ref=prior["contact_ref"]
        if contact_ref and (peer or contact_ref.startswith("vk") or not c.execute("SELECT 1 FROM contacts WHERE tenant_id=? AND ref=?",(tid,contact_ref)).fetchone()):
            raise ValueError("Проверьте карточку клиента. Для записи через VK выберите профиль VK.")
        s=c.execute("SELECT * FROM services WHERE tenant_id=? AND id=? AND active=1",(tid,service_id)).fetchone()
        if not s:raise ValueError("Услуга не найдена")
        begin=local_time(start,t);end=begin+timedelta(minutes=s["minutes"])
        if wid:
            closed=c.execute("""UPDATE waiting SET closed=1 WHERE tenant_id=? AND id=? AND closed=0
                     AND service_id=? AND wanted=? AND earliest<=? AND latest>=?""",
                     (tid,wid,service_id,str(begin.date()),begin.strftime("%H:%M"),begin.strftime("%H:%M")))
            if not closed.rowcount:raise ValueError("Ожидание закрыто или время и услуга не совпадают с запросом")
        if not manual_window(t,begin,end) or collision(c,tid,begin,end):
            raise ValueError("Время занято, вне расписания или в прошлом")
        s=dict(s,price=visit_price(c,tid,s,begin.date().isoformat()))
        aid=c.execute("""INSERT INTO appointments(tenant_id,peer,service_id,service_name,price,start,"end",created,client_name)
            VALUES(?,?,?,?,?,?,?,?,?) RETURNING id""",(tid,peer,s["id"],s["name"],s["price"],stamp(begin),stamp(end),stamp(utcnow()),name)).fetchone()["id"]
        if origin:c.execute("UPDATE appointments SET origin=? WHERE id=?",(origin,aid))
        if contact_ref:c.execute("UPDATE appointments SET contact_ref=? WHERE id=?",(contact_ref,aid))
        if phone.strip():
            ref=f"vk{peer}" if peer else (contact_ref or f"m{origin or aid}")
            c.execute("""INSERT INTO contacts(tenant_id,ref,phone) VALUES(?,?,?)
                         ON CONFLICT(tenant_id,ref) DO UPDATE SET phone=excluded.phone""",(tid,ref,phone.strip()))
        if peer:c.execute("DELETE FROM pending WHERE tenant_id=? AND peer=?",(tid,peer))
        if notify and peer:
            db.enqueue(c,tid,peer,f'Мастер записал вас: {s["name"]}, {local_label(t,begin)}, {s["price"]} ₽.',dedup=f'manual-book:{tid}:{aid}')
        return aid

def change(db,tid,aid,start=None,notify=False):
    with db.tx(True) as c:
        t=studio(c,tid)
        old=c.execute("SELECT * FROM appointments WHERE tenant_id=? AND id=? AND active=1",(tid,aid)).fetchone()
        if not old or parse_dt(old["start"])<=utcnow():raise ValueError("Активная будущая запись не найдена")
        if start is not None:
            begin=local_time(start,t);end=begin+(parse_dt(old["end"])-parse_dt(old["start"]))
            if stamp(begin)==old["start"]:return aid
            if not manual_window(t,begin,end) or collision(c,tid,begin,end,aid):
                raise ValueError("Новое время недоступно. Исходная запись сохранена.")
            new_id=c.execute("""INSERT INTO appointments(tenant_id,peer,service_id,service_name,price,start,"end",created,client_name)
                VALUES(?,?,?,?,?,?,?,?,?) RETURNING id""",(tid,old["peer"],old["service_id"],old["service_name"],old["price"],
                    stamp(begin),stamp(end),stamp(utcnow()),old["client_name"])).fetchone()["id"]
            c.execute("UPDATE appointments SET origin=?,contact_ref=?,imported=? WHERE id=?",(old["origin"] or aid,old["contact_ref"],old["imported"],new_id))
            body=f'Мастер перенёс вашу запись: {old["service_name"]}, {local_label(t,begin)}, {old["price"]} ₽.'
        else:
            new_id=None
            body=f'Мастер отменил запись: {old["service_name"]}, {local_label(t,parse_dt(old["start"]))}.'
        c.execute("UPDATE appointments SET active=0,outcome=? WHERE tenant_id=? AND id=?",("moved" if new_id else "cancelled",tid,aid))
        # An old confirmation must not resurrect a previous plan after a manual change.
        if old["peer"]:c.execute("DELETE FROM pending WHERE tenant_id=? AND peer=?",(tid,old["peer"]))
        if notify and old["peer"]:db.enqueue(c,tid,old["peer"],body,dedup=f'manual-change:{tid}:{aid}')
        return new_id

def close_time(db,tid,start,end):
    with db.tx(True) as c:
        t=studio(c,tid);a,b=local_time(start,t),local_time(end,t)
        if a<utcnow() or b<=a:raise ValueError("Проверьте даты и время")
        if collision(c,tid,a,b):raise ValueError("Интервал пересекается с существующей записью или закрытым временем. Ничего не изменено.")
        return c.execute('INSERT INTO blocks(tenant_id,start,"end") VALUES(?,?,?) RETURNING id',(tid,stamp(a),stamp(b))).fetchone()["id"]

def open_time(db,tid,bid):
    with db.tx(True) as c:
        if not c.execute("DELETE FROM blocks WHERE tenant_id=? AND id=?",(tid,bid)).rowcount:
            raise ValueError("Интервал не найден")
