"""Transactional migration. Previews never mutate the calendar or send messages."""
import csv
import hashlib
import io
import json
import re
import secrets
from datetime import datetime,date,time,timedelta
from zipfile import ZipFile
from fastapi import Depends,Form,HTTPException,UploadFile,File
from fastapi.responses import Response
from . import manual,portable
from .store import collision,visit_price,stamp,utcnow,local_label,parse_dt
from .ui import e

FIELDS={"services":["Услуга","Цена","Минуты"],"people":["Имя","Телефон","Заметка"],
        "visits":["Дата","Время","Имя","Услуга","Телефон"]}
TITLES={"services":"Прайс","people":"Клиенты","visits":"Перенос записей"}
ALIASES={"Услуга":["название","название услуги","наименование","услуга"],
 "Минуты":["длительность","минут","продолжительность","длительность мин"],
 "Цена":["цена ₽","стоимость","стоимость ₽","цена руб"],"Имя":["клиент","фио","имя клиента"],
 "Телефон":["тел","мобильный","номер телефона"],"Заметка":["комментарий","заметки","заметка для себя"],
 "Дата":["дата визита","дата записи","дата и время","начало"],"Время":["время начала","время визита"]}
LIMIT=250000

def cell(value):
    if isinstance(value,datetime):return value.strftime("%d.%m.%Y %H:%M" if value.time()!=time.min else "%d.%m.%Y")
    if isinstance(value,date):return value.strftime("%d.%m.%Y")
    if isinstance(value,time):return value.strftime("%H:%M")
    if isinstance(value,float) and value.is_integer():return str(int(value))
    return "" if value is None else str(value).strip()

def read_file(filename,data,sheet=""):
    if not data or len(data)>3_000_000:raise ValueError("Размер файла должен быть от 1 байта до 3 МБ")
    try:
        if filename.lower().endswith(".xlsx"):
            from openpyxl import load_workbook
            with ZipFile(io.BytesIO(data)) as archive:
                if len(archive.infolist())>300 or sum(f.file_size for f in archive.infolist())>16000000:raise ValueError()
                for f in archive.infolist():
                    if f.filename.endswith((".xml",".rels")) and b"<!DOCTYPE" in archive.read(f).replace(b"\0",b""):raise ValueError()
            book=load_workbook(io.BytesIO(data),read_only=True,keep_links=False)
            try:
                if sheet and sheet not in book.sheetnames:
                    raise ValueError("Лист не найден. Доступны " + ", ".join(book.sheetnames))
                ws=book[sheet] if sheet else book.worksheets[0]
                if (ws.max_column or 0)>50 or (ws.max_row or 0)>501:raise ValueError("Разделите лист на части до 500 строк и 50 столбцов")
                ws.reset_dimensions()
                rows=[]
                for row in ws.iter_rows(max_row=502,max_col=51):
                    if any(x.data_type in ("f","e") for x in row):raise ValueError("Вместо формул и ошибок вставьте значения")
                    values=[cell(x.value) for x in row]
                    while values and not values[-1]:values.pop()
                    rows.append(values)
                if len(rows)>501 or any(len(r)>50 for r in rows):
                    raise ValueError("Разделите лист на части до 500 строк и 50 столбцов")
            finally:book.close()
        elif filename.lower().endswith(".csv"):
            try:text=data.decode("utf-8-sig")
            except UnicodeDecodeError:text=data.decode("cp1251")
            delimiter=max([";","\t",","],key=text.splitlines()[0].count)
            rows=[]
            for row in csv.reader(io.StringIO(text),delimiter=delimiter,strict=True):
                if len(rows)>=501:raise ValueError("Разделите CSV на части до 500 строк")
                rows.append(row)
        else:raise ValueError("Нужен файл XLSX или CSV")
    except Exception as exc:
        if type(exc) is ValueError and str(exc).startswith(("Лист","Вместо","Разделите","Нужен")):raise
        raise ValueError("Не удалось прочитать файл. Сохраните таблицу в CSV или вставьте строки из Excel.") from None
    return clean(rows)

def clean(rows):
    if not isinstance(rows,list):raise ValueError("Проверьте таблицу")
    result=[]
    for row in rows:
        if not isinstance(row,list) or len(row)>50 or any(not isinstance(x,str) or "\0" in x for x in row):raise ValueError("Проверьте данные и число столбцов")
        if any(s.strip() for s in row):result.append([s.strip() for s in row])
    if not 1<=len(result)<=501 or len(json.dumps(result,ensure_ascii=False))>LIMIT:
        raise ValueError("Нужна непустая таблица до 500 строк и 250 тысяч символов")
    return result

def mapped(rows,kind,cols,header):
    rows=clean(rows)
    required=3 if kind=="services" else len(FIELDS[kind])-1
    combined=kind=="visits" and len(cols)==5 and cols[0]==cols[1] and cols[0]>=0
    used=[i for i in (cols[1:] if combined else cols) if i>=0]
    if len(cols)!=len(FIELDS[kind]) or min(cols[:required])<0 or len(set(used))!=len(used) or max(used)>=max(map(len,rows)):
        raise ValueError("Выберите отдельный столбец для каждого обязательного поля")
    out=io.StringIO()
    for r in rows[int(header):]:
        values=[r[i] if 0<=i<len(r) else "" for i in cols]
        if any("\n" in x or "\r" in x or "\t" in x for x in values):raise ValueError("Удалите переносы строк и табуляцию внутри ячеек")
        if combined:
            parts=values[0].replace("T"," ").split()
            if len(parts)!=2:raise ValueError("Для общей колонки нужны дата и время в каждой строке")
            values[:2]=parts
        if kind=="visits":
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}",values[0]):values[0]=".".join(reversed(values[0].split("-")))
            if values[1].endswith(":00") and values[1].count(":")==2:values[1]=values[1][:-3]
        csv.writer(out,delimiter=";",lineterminator="\n").writerow(values)
    return out.getvalue()

def phone_key(value):
    if not re.fullmatch(r"[+() 0-9.\-]+",value):return ""
    digits=re.sub("[^0-9]","",value)
    if len(digits)==10:return "7"+digits
    if len(digits)==11 and digits.startswith("8"):return "7"+digits[1:]
    return digits if 11<=len(digits)<=15 else ""

def signature(value):
    return hashlib.sha256(json.dumps(value,default=str,sort_keys=True).encode()).hexdigest()

def batch(db,tid,text,expected="",kind="visits"):
    lines=[s for s in text.splitlines() if s.strip()]
    if kind not in FIELDS or len(text)>LIMIT or not 1<=len(lines)<=(200 if kind=="visits" else 500):
        raise ValueError("Проверьте размер списка. До 200 визитов или 500 клиентов и услуг")
    rows=[]
    with db.tx(True) as c:
        t=manual.studio(c,tid)
        services={};people={};contacts={}
        for r in c.execute("SELECT * FROM services WHERE tenant_id=?",(tid,)):
            services.setdefault(r["name"].strip().casefold(),[]).append(r)
        if kind!="services":
            for ref,p in portable.customers(c,tid).items():
                key=phone_key(p["phone"])
                if key:people.setdefault(key,[]).append((ref,p["name"].strip().casefold(),p["note"]))
        errors=[]
        for i,line in enumerate(lines,1):
            try:
                v=[s.strip() for s in next(csv.reader([line],delimiter="\t" if "\t" in line else ";",strict=True))]
                if len(v)==len(FIELDS[kind])-1 and kind!="services":v.append("")
                if len(v)!=len(FIELDS[kind]) or "\0" in line:raise ValueError("Проверьте столбцы")
                if kind=="services":
                    name,price,mins=v
                    if not 1<=len(name)<=160:raise ValueError("Проверьте название")
                    price=int(price.replace(" ","").replace("\xa0","").rstrip("₽"))
                    mins=int(mins)
                    if not 0<=price<=10000000 or not 15<=mins<=720:raise ValueError("Проверьте цену и длительность")
                    existing=services.get(name.casefold(),[])
                    if existing:
                        if len(existing)!=1 or (existing[0]["price"],existing[0]["minutes"],existing[0]["active"])!=(price,mins,1):
                            raise ValueError("Такая услуга уже есть с другими параметрами или выключена")
                        rows.append(("skip",name,price,mins))
                    else:
                        services[name.casefold()]=[dict(price=price,minutes=mins,active=1)]
                        rows.append(("add",name,price,mins))
                    continue
                if kind=="people":name,phone,note=v
                else:
                    day,clock,name,title,phone=v
                    note=""
                if not 1<=len(name)<=160 or len(phone)>48 or len(note)>3000:raise ValueError("Проверьте имя, телефон или заметку")
                key=phone_key(phone)
                if not key and kind=="people":raise ValueError("Нужен полный телефон с кодом города или оператора")
                match=people.get(key,[])
                if len(match)>1 or (match and match[0][1]!=name.casefold()):
                    raise ValueError("Телефон совпадает с другой карточкой. Уточните имя и номер")
                ref=match[0][0] if match else ""
                if kind=="people" and match and note and note!=match[0][2]:raise ValueError("Карточка уже есть, заметка отличается")
                if kind=="visits" and ref.startswith("vk"):raise ValueError("Есть клиент VK. Добавьте визит из его карточки или оставьте телефон пустым")
                if not match and key:
                    ref=f"new{i}"
                    contacts[ref]=(name,phone,note)
                    people[key]=[(ref,name.casefold(),note)]
                if kind=="people":
                    rows.append(("skip" if match else "add",name,phone,note,ref))
                    continue
                when=datetime.strptime(day+" "+clock,"%d.%m.%Y %H:%M")
                if not 2000<=when.year<=2200:raise ValueError("Проверьте год")
                start=manual.local_time(when.isoformat(),t)
                choices=services.get(title.casefold(),[])
                if len(choices)!=1 or not choices[0]["active"]:raise ValueError("Нет однозначной активной услуги в прайсе")
                s=choices[0];end=start+timedelta(minutes=s["minutes"])
                if not manual.manual_window(t,start,end) or collision(c,tid,start,end) or any(r[0]<end and r[1]>start for r in rows):
                    raise ValueError("Время занято, вне графика или в прошлом")
                rows.append((start,end,name,phone,s["id"],s["name"],visit_price(c,tid,s,str(start.date())),ref))
            except (ValueError,csv.Error,OverflowError) as exc:
                why=str(exc) if str(exc)[:1] and "А"<=str(exc)[0]<="Я" else "Проверьте дату, время, цену и формат полей"
                errors.append(f"Строка {i}. {why}")
        if errors:raise ValueError("\n".join(errors))
        digest=signature([tid,t["timezone"],kind,rows])
        if expected:
            if digest!=expected:raise ValueError("Данные изменились. Проверьте список ещё раз")
            changes=[];refs={}
            def remember(table,col,value):
                r=c.execute(f"SELECT * FROM {table} WHERE tenant_id=? AND {col}=?",(tid,value)).fetchone()
                changes.append((table,col,value,signature(dict(r))))
            for key,(n,p,note) in contacts.items():
                ref="c"+secrets.token_hex(8)
                c.execute("INSERT INTO contacts(tenant_id,ref,name,phone,note) VALUES(?,?,?,?,?)",(tid,ref,n,p,note))
                refs[key]=ref
                remember("contacts","ref",ref)
            if kind=="visits":
                for start,end,name,phone,sid,title,price,ref in rows:
                    aid=manual.add(db,tid,sid,start.replace(tzinfo=None).isoformat(),name,phone="" if ref else phone,
                                   connection=c,contact_ref=refs.get(ref,ref) or None)
                    c.execute("UPDATE appointments SET imported=1 WHERE tenant_id=? AND id=?",(tid,aid))
                    if not ref and phone:remember("contacts","ref",f"m{aid}")
                    remember("appointments","id",aid)
            elif kind=="services":
                for action,name,price,mins in rows:
                    if action=="skip":continue
                    sid=c.execute("INSERT INTO services(tenant_id,name,price,minutes) VALUES(?,?,?,?) RETURNING id",(tid,name,price,mins)).fetchone()["id"]
                    remember("services","id",sid)
            if changes:
                c.execute("INSERT INTO imports(tenant_id,created,kind,changes) VALUES(?,?,?,?)",(tid,stamp(utcnow()),kind,json.dumps(changes)))
    return rows,digest

def undo(db,tid,bid):
    with db.tx(True) as c:
        entry=c.execute("SELECT * FROM imports WHERE tenant_id=? AND undone IS NULL ORDER BY id DESC LIMIT 1",(tid,)).fetchone()
        if not entry or entry["id"]!=bid or parse_dt(entry["created"])<utcnow()-timedelta(days=1):
            raise ValueError("Отмена доступна для последнего переноса в течение суток")
        changes=json.loads(entry["changes"])
        created_contacts={x[2] for x in changes if x[0]=="contacts"}
        for table,col,key,digest in reversed(changes):
            if (table,col) not in (("appointments","id"),("contacts","ref"),("services","id")):raise ValueError("Неизвестный тип данных")
            row=c.execute(f"SELECT * FROM {table} WHERE tenant_id=? AND {col}=?",(tid,key)).fetchone()
            used=not row or signature(dict(row))!=digest
            if table=="contacts":
                used=used or c.execute("SELECT 1 FROM appointments WHERE tenant_id=? AND contact_ref=?",(tid,key)).fetchone()
            elif table=="appointments":
                used=used or row["start"]<=stamp(utcnow()) or c.execute("SELECT 1 FROM appointments WHERE tenant_id=? AND origin=?",(tid,key)).fetchone()
                if not used and not row["contact_ref"] and f"m{key}" not in created_contacts:
                    used=c.execute("SELECT 1 FROM contacts WHERE tenant_id=? AND ref=?",(tid,f"m{key}")).fetchone()
            else:
                used=used or any(c.execute(f"SELECT 1 FROM {dep} WHERE tenant_id=? AND service_id=?",(tid,key)).fetchone() for dep in ("appointments","offers","waiting"))
                used=used or c.execute("SELECT 1 FROM pending WHERE tenant_id=? AND expires>?",(tid,stamp(utcnow()))).fetchone()
            if used:raise ValueError("После переноса данные уже менялись или используются. Отмена всего пакета остановлена")
            c.execute(f"DELETE FROM {table} WHERE tenant_id=? AND {col}=?",(tid,key))
        c.execute("UPDATE imports SET undone=? WHERE id=?",(stamp(utcnow()),bid))

def install(app,db,access,check,hidden,studio,page):
    def screen(tid,a,kind,text="",note="",preview=None,source=None):
        if kind not in FIELDS:raise HTTPException(400)
        t=studio(tid)
        base=f"/studio/{tid}/import"
        fields=FIELDS[kind]
        tag=hidden(a)+f'<input type="hidden" name="kind" value="{kind}">'
        body='<div class="row">'+''.join(f'<a class="btn {"secondary" if k!=kind else ""}" href="{base}?kind={k}">{label}</a>' for k,label in TITLES.items())+'</div>'
        if note:body+=f'<p class="notice" style="white-space:pre-wrap">{e(note)}</p>'
        if source:
            width=max(map(len,source))
            body+='<h2>Сопоставьте столбцы</h2><p>Первые три строки из файла. Проверьте выбор перед переносом.</p><div class="scroll"><table>'
            for r in source[:3]:body+='<tr>'+''.join(f'<td>{e(v[:80])}</td>' for v in r)+'</tr>'
            body+=f'</table></div><form method="post" action="{base}">{tag}<input type="hidden" name="source" value="{e(json.dumps(source,ensure_ascii=False))}">'
            headings=[x.casefold().strip() for x in source[0]]
            guesses=[next((i for i,h in enumerate(headings) if h in [label.casefold()]+ALIASES.get(label,[])),-1) for label in fields]
            if kind=="visits" and guesses[0]>=0 and guesses[1]<0:
                guesses[1]=guesses[0]
                body+="<p>Если дата и время записаны вместе, выберите один столбец для обоих полей.</p>"
            named=sum(i>=0 for i in guesses)>=2
            for j,label in enumerate(fields):
                optional=kind!="services" and j==len(fields)-1
                choice=guesses[j] if named else j
                body+=f'<label>{label}{" (необязательно)" if optional else ""}<select name="cols"><option value="-1">Пропустить</option>'
                for i in range(width):
                    values=" · ".join(r[i][:45] for r in source[:2] if i<len(r))
                    body+=f'<option value="{i}" {"selected" if i==choice else ""}>{i+1}. {e(values)}</option>'
                body+='</select></label>'
            body+=f'<label class="checkline"><input type="checkbox" name="header" value="1" {"checked" if named else ""}>Первая строка — заголовки</label><button>Проверить строки</button></form>'
            return page(t,TITLES[kind],body,a.master)
        tips={"services":"Новые услуги появятся в прайсе сразу. Совпадающие пропустим. Цены в рублях, длительность в минутах.",
              "people":"Для совпадения используем имя и полный телефон. Заметка необязательна. Существующие данные не заменяем.",
              "visits":"Только будущие визиты по графику. Дата ДД.ММ.ГГГГ, время ЧЧ:ММ. Цена и длительность из прайса с учётом акций. Без полного телефона создаётся отдельная карточка. Сообщения клиентам не отправляются."}
        body+=f'<p>{tips[kind]}</p>'
        if preview:
            items,digest=preview
            body+="<p>Проверьте значения ниже. Чтобы изменить их, исправьте строки и повторите проверку.</p>"
            count=sum(r[0]!="skip" for r in items)
            body+=f'<h2>Будет добавлено · {count}</h2><p>Совпадений пропущено · {len(items)-count}</p><div class="scroll"><table>'
            for row in items:
                if kind=="visits":
                    start,end,name,phone,sid,title,price,ref=row
                    values=[f"{start:%d.%m.%Y %H:%M}–{end:%H:%M}",name,phone,title,f"{price} ₽","Новая карточка" if ref.startswith("new") or not ref else "Существующая карточка"]
                else:values=["Пропуск" if row[0]=="skip" else "Добавить",*row[1:4]]
                body+='<tr>'+''.join(f'<td>{e(x)}</td>' for x in values)+'</tr>'
            body+='</table></div>'
            if count:
                body+=f'<form method="post" action="{base}">{tag}<textarea hidden name="text" id="approved-rows">{e(text)}</textarea><button name="expected" value="{digest}">Подтвердить перенос ({count})</button></form>'
        body+=f"""<details {"" if text else "open"}><summary>Загрузить XLSX или CSV</summary>
        <p>До 3 МБ. До 200 визитов или 500 клиентов и услуг. <a href="{base}/template?kind={kind}">Скачать шаблон Excel</a></p>
        <form method="post" action="{base}/upload" enctype="multipart/form-data">{tag}
        <label>Файл<input type="file" required name="file" accept=".xlsx,.csv"></label>
        <label>Название листа Excel (если нужен не первый)<input name="sheet" maxlength="31"></label>
        <button class="secondary">Выбрать столбцы</button></form></details>
        <form method="post" action="{base}">{tag}<label>Или вставьте строки из Excel без заголовков. Порядок полей — {" · ".join(fields)}
        <textarea name="text" id="editable-rows" required maxlength="{LIMIT}" rows="5">{e(text)}</textarea></label>
        <button class="secondary">Проверить без сохранения</button></form>"""
        if preview:
            body+="""<script>
            (()=>{const approved=document.getElementById('approved-rows');
            if(approved)document.getElementById('editable-rows').addEventListener('input',()=>{
              const b=approved.form.querySelector('button');
              b.disabled=true;b.textContent='Данные изменились. Проверьте строки ещё раз';
            })})();
            </script>"""
        last=db.rows("SELECT * FROM imports WHERE tenant_id=? AND undone IS NULL ORDER BY id DESC LIMIT 1",(tid,))
        if last and parse_dt(last[0]["created"])>=utcnow()-timedelta(days=1):
            item=last[0]
            body+=f"""<hr><details><summary>Отменить последний перенос · {TITLES[item["kind"]]} · {local_label(t,parse_dt(item["created"]))}</summary>
            <form method="post" action="{base}/undo">{tag}<p>В течение суток можно убрать добавленные данные, пока они не изменены и не используются.</p>
            <label class="checkline"><input required type="checkbox" name="confirm" value="1">Убрать весь последний пакет</label>
            <button class="secondary" name="bid" value="{item["id"]}">Отменить перенос</button></form></details>"""
        return page(t,TITLES[kind],body,a.master)

    @app.get("/studio/{tid}/import")
    def start(tid:int,kind:str="visits",_=Depends(access)):return screen(tid,_,kind)

    @app.get("/studio/{tid}/import/template")
    def template(tid:int,kind:str="visits",_=Depends(access)):
        from openpyxl import Workbook
        from openpyxl.styles import Font,PatternFill
        from openpyxl.utils import get_column_letter
        studio(tid)
        if kind not in FIELDS:raise HTTPException(400)
        wb=Workbook();ws=wb.active;ws.title=TITLES[kind];ws.freeze_panes="A2"
        ws.append(FIELDS[kind])
        for x in ws[1]:
            x.font=Font(color="FFFFFF",bold=True)
            x.fill=PatternFill("solid",fgColor="733349")
            col=ws.column_dimensions[get_column_letter(x.column)]
            col.width=32 if x.value in ("Услуга","Имя","Заметка") else 20
            if x.value=="Телефон":col.number_format="@"
        buf=io.BytesIO();wb.save(buf)
        return Response(buf.getvalue(),media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition":f'attachment; filename="{kind}.xlsx"'})

    @app.post("/studio/{tid}/import/upload")
    def upload(tid:int,file:UploadFile=File(),sheet:str=Form(""),kind:str=Form(),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        try:data=read_file(file.filename or "",file.file.read(3000001),sheet.strip())
        except ValueError as exc:return screen(tid,_,kind,note=str(exc))
        return screen(tid,_,kind,source=data)

    @app.post("/studio/{tid}/import")
    def submit(tid:int,text:str=Form("",max_length=LIMIT),kind:str=Form("visits"),source:str=Form("",max_length=LIMIT),
               cols:list[int]=Form([]),header:bool=Form(False),expected:str=Form(""),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        if kind not in FIELDS:raise HTTPException(400)
        values=None
        if source:
            try:
                values=clean(json.loads(source))
                text=mapped(values,kind,cols,header)
            except (ValueError,RecursionError) as exc:return screen(tid,_,kind,note=str(exc),source=values)
        try:items,digest=batch(db,tid,text,expected,kind)
        except ValueError as exc:return screen(tid,_,kind,text,str(exc)+". Ничего не добавлено.")
        if expected:return screen(tid,_,kind,note=f"Готово. Добавлено — {sum(r[0]!='skip' for r in items)}. Проверьте данные в кабинете.")
        return screen(tid,_,kind,text,preview=(items,digest))

    @app.post("/studio/{tid}/import/undo")
    def rollback(tid:int,bid:int=Form(),kind:str=Form(),confirm:int=Form(0),csrf_token:str=Form(),_=Depends(access)):
        check(csrf_token,_)
        if confirm!=1 or kind not in FIELDS:raise HTTPException(400)
        try:undo(db,tid,bid)
        except ValueError as exc:return screen(tid,_,kind,note=str(exc))
        return screen(tid,_,kind,note="Последний перенос отменён.")
