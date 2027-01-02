"""One reusable questionnaire for operator, offline sharing and test studios."""
import json
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .store import validate_hours, stamp, utcnow
from .ui import CSS, e, page

class Service(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=160)
    price: int = Field(ge=0, le=10_000_000)
    minutes: int = Field(ge=15, le=720)

class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=160)
    timezone: str = Field(min_length=1, max_length=100)
    services: list[Service] = Field(min_length=1, max_length=100)
    hours: dict[str, list[list[str]]]
    address: str = Field(default="", max_length=500)
    notes: str = Field(default="", max_length=10000)

    @field_validator("timezone")
    @classmethod
    def timezone_exists(cls, value):
        try: ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError): raise ValueError("Неизвестный часовой пояс")
        return value

    @field_validator("hours")
    @classmethod
    def valid_hours(cls, value):
        validate_hours(value)
        if not any(value.values()): raise ValueError("Выберите хотя бы один рабочий день")
        return value

    @field_validator("services")
    @classmethod
    def unique_services(cls, value):
        if len({s.name.casefold() for s in value}) != len(value):
            raise ValueError("Названия услуг должны различаться")
        return value

    def faq(self):
        return "\n".join(filter(None, [f"Адрес: {self.address}" if self.address else "", self.notes]))

def parse_profile(raw):
    if len(raw)>100_000: raise ValueError("Анкета слишком большая")
    return Profile.model_validate_json(raw)

def save(db, profile, kind, draft_id=None):
    if kind not in ("pilot","test"): raise ValueError("Неверный тип анкеты")
    with db.tx(True) as c:
        if draft_id is not None:
            if not c.execute("UPDATE onboarding SET profile=? WHERE id=? AND tenant_id IS NULL",
                    (profile.model_dump_json(),draft_id)).rowcount:
                raise ValueError("Анкета уже подключена или не найдена")
            return draft_id
        return c.execute("INSERT INTO onboarding(kind,profile,created) VALUES(?,?,?) RETURNING id",
                         (kind,profile.model_dump_json(),stamp(utcnow()))).fetchone()["id"]

def connect(db, draft_id, group_id, owner_id, token):
    group_id=str(group_id).strip()
    m=re.fullmatch(r"(?:https?://(?:www\.)?vk\.(?:ru|com)/(?:club|public))?(\d{1,18})/?",group_id)
    if not m or int(m[1])<=0 or owner_id<=0: raise ValueError("Укажите числовые ID сообщества и владельца")
    group_id=int(m[1])
    with db.tx(True) as c:
        draft=c.execute("SELECT * FROM onboarding WHERE id=?",(draft_id,)).fetchone()
        if not draft: raise ValueError("Анкета не найдена")
        if draft["tenant_id"] is not None:
            existing=c.execute("SELECT group_id FROM tenants WHERE id=?",(draft["tenant_id"],)).fetchone()
            if existing["group_id"]==group_id:return draft["tenant_id"]
            raise ValueError("Анкета уже подключена к другой группе")
        if c.execute("SELECT id FROM tenants WHERE group_id=?",(group_id,)).fetchone():
            raise ValueError("Эта группа уже подключена. Выберите другую.")
        p=parse_profile(draft["profile"])
        tid=c.execute("""INSERT INTO tenants(group_id,name,token,owner_id,timezone,hours,faq,enabled)
                   VALUES(?,?,?,?,?,?,?,0) RETURNING id""",
                   (group_id,p.name,token.strip(),owner_id,p.timezone,json.dumps(p.hours),p.faq())).fetchone()["id"]
        for s in p.services:
            c.execute("INSERT INTO services(tenant_id,name,price,minutes) VALUES(?,?,?,?)",(tid,s.name,s.price,s.minutes))
        c.execute("UPDATE onboarding SET tenant_id=? WHERE id=?",(tid,draft_id))
        return tid

CATALOG={
    "Ногти":[("Маникюр без покрытия",60),("Маникюр с покрытием",120),("Наращивание ногтей",150),("Коррекция ногтей",120),("Снятие покрытия",30),("Педикюр",90)],
    "Ресницы и брови":[("Наращивание ресниц",120),("Ламинирование ресниц",60),("Коррекция бровей",30),("Окрашивание бровей",30),("Ламинирование бровей",60)],
    "Волосы":[("Женская стрижка",60),("Мужская стрижка",30),("Укладка",60),("Окрашивание волос",120)],
}
ZONES=[("Europe/Kaliningrad","Калининград"),("Europe/Moscow","Москва"),("Europe/Samara","Самара"),("Asia/Yekaterinburg","Екатеринбург"),("Asia/Omsk","Омск"),("Asia/Krasnoyarsk","Красноярск / Новосибирск"),("Asia/Irkutsk","Иркутск"),("Asia/Yakutsk","Якутск"),("Asia/Vladivostok","Владивосток"),("Asia/Magadan","Магадан"),("Asia/Kamchatka","Камчатка"),("Asia/Almaty","Казахстан")]
DAYS=["Понедельник","Вторник","Среда","Четверг","Пятница","Суббота","Воскресенье"]
FORM_CSS="""
.onboard{max-width:850px;margin:auto}.onboard section{padding:20px 24px}
.onboard h2{margin-bottom:14px}.onboard h3{margin:14px 0 4px;color:var(--green)}
.pick{display:grid;grid-template-columns:minmax(140px,1fr) 108px 108px;align-items:center;gap:8px;padding:5px 0;border-bottom:1px solid var(--line)}
.pick input{margin:0!important}.pick label{overflow-wrap:anywhere;white-space:normal}
.pick input:disabled{background:#f2f4f0;color:#89948b}.pick .checkline{white-space:normal}
.daypick{display:grid;grid-template-columns:minmax(130px,1fr) 130px 130px;align-items:center;gap:10px;margin:5px 0}.daypick input{margin:0!important}
.onboard textarea{min-height:100px}.onboard .formfoot{margin:20px 0}.wizardbar{display:none;margin:14px 0}.wizardbar .progress{margin:8px 0}.wizard-nav{display:none}.wizard .wizardbar,.wizard .wizard-nav{display:block}.wizard .wizard-nav .row{justify-content:space-between}.wizard [hidden]{display:none!important}.wizard .formfoot{display:none}.wizard .formfoot.last{display:flex}.wizard .wizard-nav button{font-size:15px;padding:12px 20px}.wizard .formfoot button{font-size:15px;padding:12px 20px}
@media(max-width:520px){.onboard section{padding:15px}.pick{grid-template-columns:minmax(100px,1fr) 75px 70px;gap:5px}.daypick{grid-template-columns:minmax(90px,1fr) 85px 85px;gap:5px}.pick input,.daypick input{padding:7px!important}}
"""
SCRIPT=r"""
<script>
const form=document.querySelector('#questionnaire');
const priceBox=form.querySelector('#bulk-prices');
form.querySelector('#apply-prices').onclick=()=>{
 const status=form.querySelector('#price-status'),plan=[],errors=[];
 const rows=[...form.querySelectorAll('.pick[data-service]')];
 const key=s=>s.trim().toLocaleLowerCase('ru');
 const names=new Set();
 const existing=new Map(rows.map(r=>[key(r.dataset.service||r.querySelector('.custom-name').value),r]));
 priceBox.value.split(/\r?\n/).forEach((line,i)=>{
   if(!line.trim())return;
   const parts=line.split(/[;\t]/).map(s=>s.trim());
   const [name,price,mins]=parts;
   const amount=(price||'').replace(/[\s₽]/g,'');
   const row=existing.get(key(name));
   if(parts.length!==3||!name||name.length>160||!/^\d+$/.test(amount)||+amount>10000000||!/^\d+$/.test(mins)||+mins<15||+mins>720||names.has(key(name))){
     errors.push(i+1);return;
   }
   names.add(key(name));plan.push({name,amount,mins,row});
 });
 if(errors.length||!plan.length){status.textContent=errors.length?'Проверьте строки '+errors.join(', ')+'. Ничего не изменилось.':'Вставьте прайс.';return}
 const selected=r=>r.querySelector('input[type=checkbox]').checked;
 if(rows.filter(selected).length+plan.filter(p=>!p.row||!selected(p.row)).length>100){status.textContent='Выберите до 100 услуг.';return}
 if(plan.some(p=>p.row&&selected(p.row))&&!confirm('Обновить цены и длительность уже выбранных услуг из списка?'))return;
 for(let {name,amount,mins,row} of plan){
   if(!row){
     row=document.querySelector('#custom-template').content.firstElementChild.cloneNode(true);
     row.querySelector('.custom-name').value=name;document.querySelector('#custom').append(row);wire(row);
   }
   row.querySelector('input[type=checkbox]').checked=true;
   row.querySelector('.price').value=amount;row.querySelector('.minutes').value=mins;sync(row);
 }
 priceBox.value='';status.textContent='Заполнено услуг — '+plan.length+'. Проверьте цены и время ниже.';
};
priceBox.addEventListener('input',()=>priceBox.setCustomValidity(''));
const shifts=[...form.querySelectorAll('.daypick')];
let previousWeek;
const undoWeek=form.querySelector('#undo-week');
form.querySelector('#copy-shift').onclick=()=>{
 const chosen=shifts.filter(r=>r.querySelector('input').checked);
 if(chosen.length<2){alert('Отметьте хотя бы два рабочих дня.');return}
 const first=chosen[0],a=first.querySelector('.start').value,b=first.querySelector('.end').value;
 if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(a)||!/^(([01]\d|2[0-3]):[0-5]\d|24:00)$/.test(b)||a>=b){alert('Проверьте часы первого рабочего дня.');return}
 previousWeek=chosen.map(r=>[r,r.querySelector('.start').value,r.querySelector('.end').value]);
 chosen.forEach(r=>{r.querySelector('.start').value=a;r.querySelector('.end').value=b});
 undoWeek.hidden=false;
};
undoWeek.onclick=()=>{
 previousWeek.forEach(([r,a,b])=>{r.querySelector('.start').value=a;r.querySelector('.end').value=b});
 undoWeek.hidden=true;
};

if(form.dataset.wizard==='1'){
  const steps=[...form.querySelectorAll('section')],bar=document.querySelector('.wizardbar');
  let current=0;const next=document.querySelector('#wizard-next'),back=document.querySelector('#wizard-back'),footer=form.querySelector('.formfoot');
  function show(i){current=i;steps.forEach((s,j)=>s.hidden=j!==i);
    bar.querySelector('.progress-label').textContent='Шаг '+(i+1)+' из '+steps.length;
    bar.querySelector('.progress span').style.width=((i+1)/steps.length*100)+'%';
    back.disabled=i===0;next.hidden=i===steps.length-1;footer.classList.toggle('last',i===steps.length-1);
    window.scrollTo({top:0,behavior:'smooth'});
  }
  function valid(i){
    for(const f of steps[i].querySelectorAll('input,select,textarea')){if(!f.checkValidity()){show(i);f.reportValidity();return false;}}
    const picks=steps[i].querySelectorAll('.pick[data-service]');
    if(picks.length){
      if(priceBox.value.trim()){alert('Нажмите «Заполнить услуги» или очистите вставленный прайс.');return false}
      const selected=[...picks].filter(r=>r.querySelector('input[type=checkbox]').checked);
      if(!selected.length){alert('Выберите хотя бы одну услугу.');return false;}
      const names=selected.map(r=>(r.dataset.service||r.querySelector('.custom-name').value).trim().toLocaleLowerCase('ru'));
      if(names.some(n=>!n)||new Set(names).size!==names.length){alert('Укажите разные непустые названия услуг.');return false;}
    }
    const days=steps[i].querySelectorAll('.daypick');
    if(days.length){
      const selected=[...days].filter(r=>r.querySelector('input[type=checkbox]').checked);
      if(!selected.length){alert('Выберите хотя бы один рабочий день.');return false;}
      for(const r of selected){
        const a=r.querySelector('.start').value,b=r.querySelector('.end').value;
        if(!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(a)||!(/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(b)||b==='24:00')||a>=b){alert('Окончание рабочего дня должно быть позже начала.');return false;}
      }
    }
    return true;
  }
  // Validate every step before submission and make errors visible on the relevant page.
  form.noValidate=true;form.classList.add('wizard');show(0);
  next.addEventListener('click',()=>{if(valid(current))show(current+1);});
  back.addEventListener('click',()=>show(current-1));
  form.addEventListener('submit',event=>{
    if(current!==steps.length-1){event.preventDefault();if(valid(current))show(current+1);return;}
    for(let i=0;i<steps.length;i++){
      if(!valid(i)){event.preventDefault();show(i);return;}
    }
  });
}
function sync(row){let checked=row.querySelector('input[type=checkbox]').checked;
  for(const field of row.querySelectorAll('input:not([type=checkbox])')){field.disabled=!checked;field.required=checked;}}
function wire(row){row.querySelector('input[type=checkbox]').addEventListener('change',()=>sync(row));sync(row);}
document.querySelectorAll('.pick[data-service],.daypick').forEach(wire);
document.querySelector('#add-custom').addEventListener('click',()=>{
  const row=document.querySelector('#custom-template').content.firstElementChild.cloneNode(true);
  document.querySelector('#custom').append(row);wire(row);row.querySelector('.custom-name').focus();
});
form.addEventListener('submit',event=>{
  if(event.defaultPrevented)return;
  if(priceBox.value.trim()){event.preventDefault();alert('Нажмите «Заполнить услуги» или очистите вставленный прайс.');return;}
  const services=[...document.querySelectorAll('.pick[data-service]')].filter(r=>r.querySelector('input[type=checkbox]').checked).map(r=>({
    name:r.dataset.service||r.querySelector('.custom-name').value.trim(),
    price:Number(r.querySelector('.price').value),minutes:Number(r.querySelector('.minutes').value)
  }));
  const hours={};for(const r of document.querySelectorAll('.daypick')){
    if(!r.querySelector('input[type=checkbox]').checked)continue;
    const a=r.querySelector('.start').value,b=r.querySelector('.end').value;
    if(!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(a)||!(/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(b)||b==="24:00")||a>=b){event.preventDefault();alert('Проверьте рабочие часы: время от 00:00 до 24:00, окончание позже начала.');return;}
    // Preserve internal breaks even when changing the start or end of a shift.
    const saved=JSON.parse(r.dataset.intervals||'[]');
    let cursor=a,parts=[];
    for(let i=1;i<saved.length;i++){
      const left=saved[i-1][1],right=saved[i][0];
      if(left>=b||right<=cursor)continue;
      if(cursor<left)parts.push([cursor,left]);
      cursor=right;
    }
    if(cursor<b)parts.push([cursor,b]);
    if(!parts.length){event.preventDefault();alert('Этот период целиком попадает в перерыв. Измените часы или снимите галочку дня.');return}
    hours[r.dataset.day]=parts;
  }
  if(!services.length||!Object.keys(hours).length){event.preventDefault();alert('Отметьте услуги и рабочие дни.');return;}
  if(services.some(s=>!s.name)||new Set(services.map(s=>s.name.toLocaleLowerCase('ru'))).size!==services.length){event.preventDefault();alert('Укажите разные непустые названия услуг.');return;}
  const profile={name:form.elements.studio_name.value.trim(),timezone:form.elements.timezone.value,services,hours,address:form.elements.address.value.trim(),notes:form.elements.notes.value.trim()};
  const raw=JSON.stringify(profile,null,2);form.elements.profile_json.value=raw;
  if(form.dataset.offline==='1'){
    event.preventDefault();const url=URL.createObjectURL(new Blob([raw],{type:'application/json'}));
    const a=document.createElement('a');a.href=url;a.download='anketa-mastera.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),3000);
    document.querySelector('#saved').textContent='Анкета скачана. Отправьте этот JSON администратору сервиса.';
  }
});
</script>
"""

def questionnaire(profile=None,kind="pilot",hidden="",draft_id=None,offline=False,public_action=None,extra_fields="",error=""):
    p=profile.model_dump() if profile else {}
    chosen={s["name"]:s for s in p.get("services",[])}
    def row(name,minutes,custom=False,checked=False):
        s=chosen.pop(name,None)
        checked=bool(s) or checked
        title=f'<input class="custom-name" aria-label="Название услуги" maxlength="160" value="{e(name)}" placeholder="Своя услуга">' if custom else e(name)
        return f'<div class="pick" data-service="{"" if custom else e(name)}"><label class="checkline"><input type="checkbox" {"checked" if checked else ""}>{title}</label><input class="price" type="number" aria-label="Цена, ₽" min="0" max="10000000" placeholder="₽" value="{s["price"] if s else ""}"><input class="minutes" type="number" aria-label="Длительность, мин" min="15" max="720" value="{s["minutes"] if s else minutes}"></div>'
    cats="".join(f'<h3>{e(category)}</h3>'+''.join(row(n,m) for n,m in items) for category,items in CATALOG.items())
    custom_rows="".join(row(n,s["minutes"],True,True) for n,s in list(chosen.items()))
    selected_zone=p.get("timezone","Asia/Krasnoyarsk")
    options=list(ZONES)
    if selected_zone not in dict(options):options.append((selected_zone,selected_zone))
    zones="".join(f'<option value="{e(z)}" {"selected" if z==selected_zone else ""}>{e(label)} · {e(z)}</option>' for z,label in options)
    days=""
    for i,day in enumerate(DAYS):
        intervals=p.get("hours",{}).get(str(i),[]) if profile else ([["10:00","19:00"]] if i<5 else [])
        a,b=(intervals[0][0],intervals[-1][1]) if intervals else ("10:00","19:00")
        # HTML time input cannot represent 24:00; keep that endpoint via a text input.
        days+=f'<div class="daypick" data-day="{i}" data-intervals="{e(json.dumps(intervals))}"><label class="checkline"><input type="checkbox" {"checked" if intervals else ""}>{e(day)}</label><input class="start" aria-label="{day}: начало" type="text" pattern="[0-2][0-9]:[0-5][0-9]" value="{e(a)}"><input class="end" aria-label="{day}: конец" type="text" pattern="[0-2][0-9]:[0-5][0-9]" value="{e(b)}"></div>'
        if len(intervals)>1:
            pauses=", ".join(left[1]+"–"+right[0] for left,right in zip(intervals,intervals[1:]) if left[1]!=right[0])
            if pauses:days+=f'<small>{e(day)} · перерывы {e(pauses)}. Они сохранятся в пределах смены.</small>'
    action="/onboarding" if draft_id is None else f"/onboarding/{draft_id}/edit"
    if public_action:action=public_action
    button="Скачать заполненную анкету" if offline else "Сохранить изменения" if public_action=="/master/profile" else "Создать мой кабинет" if public_action else "Сохранить анкету"
    label="Тестовая анкета" if kind=="test" else "Анкета мастера"
    body=f'''<style>{FORM_CSS}</style><div class="onboard"><h1>{label}</h1><p class="muted">Заполните привычные настройки работы. Подключение VK выполняется отдельно. {"Тестовые цены и часы можно изменить." if kind=="test" else ""}</p>
    <form id="questionnaire" method="post" action="{action}" data-offline="{int(offline)}" data-wizard="{int(bool(public_action))}">{hidden}<input type="hidden" name="kind" value="{e(kind)}"><input type="hidden" name="profile_json">
    {f'<p class="notice">{e(error)}</p>' if error else ""}<div class="wizardbar"><div class="progress-label"></div><div class="progress"><span></span></div></div><section><h2>1. Как вас называют клиенты?</h2><label>Имя мастера или название студии<input name="studio_name" required maxlength="160" value="{e(p.get("name",""))}" placeholder="Например, Маникюр у Анны"></label></section>
    <section><h2>2. Какие услуги вы оказываете?</h2><p class="muted">Отметьте свои услуги, впишите цены и поправьте длительность. Время в минутах.</p><details><summary>Вставить сразу весь прайс из таблицы</summary><label>Название, цена и минуты — три столбца без заголовков. Или разделите их точкой с запятой.<textarea id="bulk-prices" maxlength="40000" placeholder="Маникюр;1800;90"></textarea></label><button type="button" class="secondary" id="apply-prices">Заполнить услуги</button><p role="status" id="price-status"></p></details><div class="pick"><small>Услуга</small><small>Цена, ₽</small><small>Минуты</small></div>{cats}<h3>Свои услуги</h3><div id="custom">{custom_rows}</div><template id="custom-template">{row("",60,True,True)}</template><button type="button" class="secondary" id="add-custom" style="margin-top:12px">+ Добавить свою услугу</button></section>
    <section><h2>3. Когда вы принимаете клиентов?</h2><label>Часовой пояс<select name="timezone">{zones}</select></label><p class="muted">Отметьте рабочие дни. Время в формате 10:00. Перерывы и исключения можно настроить в календаре позже.</p>{days}<p>Можно выставить начало и конец смены только в первый отмеченный день. Перерывы у каждого дня сохранятся в пределах смены.</p><button id="copy-shift" type="button" class="secondary">Применить часы первого дня ко всем отмеченным</button> <button type="button" class="quiet" id="undo-week" hidden>Вернуть часы</button></section>
    <section><h2>4. Где вы работаете?</h2><label>Адрес (необязательно)<input name="address" maxlength="500" value="{e(p.get("address",""))}" placeholder="Город, улица, дом"></label></section>
    <section><h2>5. Что ещё нужно знать администратору?</h2><label>Условия записи, предоплата, способы оплаты, как добраться, другие вопросы (необязательно)<textarea name="notes" maxlength="10000" placeholder="Пишите своими словами">{e(p.get("notes",""))}</textarea></label></section>
    {extra_fields}<div class="wizard-nav"><div class="row"><button type="button" class="secondary" id="wizard-back">Назад</button><button type="button" id="wizard-next">Далее</button></div></div><div class="formfoot"><button>{button}</button><span id="saved" role="status"></span></div></form></div>{SCRIPT}'''
    if offline:
        return f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Анкета мастера</title><style>{CSS}</style></head><body><main>{body}</main></body></html>'
    return page(label,body,master=bool(public_action))
