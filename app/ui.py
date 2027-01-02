"""Small server-rendered studio cabinet. No frontend build or external assets."""
import html
import json
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo
from fastapi.responses import HTMLResponse
from .store import utcnow, stamp, parse_dt, local_label, intervals_for, minute_of_day, hour_label, work_windows
from .agent import dialog_link

def e(s):return html.escape(str(s),quote=True)

CSS="""
*{box-sizing:border-box} :root{color-scheme:light;--ink:#20332d;--muted:#64746c;--line:#e1e7df;--green:#24644e;--soft:#e7f1e9;--paper:#fff;--bg:#f5f6f1}
body{font:15px/1.48 system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink);background:var(--bg);margin:0}
a{color:var(--green);text-decoration:none}a:hover{text-decoration:underline}header{background:#fff;border-bottom:1px solid var(--line);padding:14px 4%;display:flex;align-items:center;justify-content:space-between;gap:12px}
.brand{font-size:17px;font-weight:750;letter-spacing:-.4px;display:flex;align-items:center;gap:10px;color:var(--ink)}.brandmark{display:grid;place-items:center;background:var(--green);color:white;border-radius:10px;width:34px;height:34px;font-size:20px}.headlink{font-size:13px;color:var(--muted)}
main{max-width:1380px;margin:auto;padding:26px 24px 60px}h1{font-size:clamp(24px,3vw,35px);line-height:1.12;margin:0 0 9px;letter-spacing:-1.2px;font-weight:720}h2{font-size:19px;letter-spacing:-.35px;line-height:1.25;margin:0}h3{font-size:14px;margin:0}
p{margin:8px 0 12px}small,.muted{font-size:13px;color:var(--muted)}section,.panel{background:#fff;border:1px solid var(--line);border-radius:16px;padding:22px;margin-bottom:18px;box-shadow:0 2px 8px #1f443607}section[id]{scroll-margin-top:15px}
label{display:block;font-size:13px;color:#4b5c53;font-weight:550}input,textarea,button,select{font:inherit}input:not([type=checkbox]):not([type=hidden]),textarea,select{width:100%;padding:10px 12px;border:1px solid #d6dfd5;background:#fff;border-radius:9px;color:var(--ink);margin:5px 0 10px;min-width:0}textarea{min-height:170px;resize:vertical}
input:focus,textarea:focus,button:focus-visible,a:focus-visible{outline:2px solid #59987b;outline-offset:2px}button,.btn{display:inline-flex;align-items:center;justify-content:center;gap:6px;padding:10px 15px;border:1px solid transparent;border-radius:9px;cursor:pointer;background:var(--green);color:#fff;font-weight:620;font-size:13px;white-space:nowrap;text-decoration:none}button:hover,.btn:hover{filter:brightness(.97);text-decoration:none}.secondary{background:#fff;color:var(--ink);border:1px solid #dce4da}.quiet{background:#edf3ec;color:var(--green);border-color:transparent}.pill{background:var(--soft);color:var(--green);padding:5px 9px;border-radius:20px;font-size:12px;font-weight:650;display:inline-block}.pill.off{background:#f2ede0;color:#816b37}
.row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.between{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(275px,1fr));gap:18px}.grid>section{margin-bottom:0}.stack{display:grid;gap:12px}.sectionhead{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.topline{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;margin-bottom:20px}.workspace-nav{display:flex;gap:6px;overflow:auto;border-bottom:1px solid var(--line);margin-bottom:20px;padding-bottom:10px}.workspace-nav a{white-space:nowrap;padding:8px 12px;border-radius:8px;color:#516359;font-weight:550;font-size:13px}.workspace-nav a:first-child{background:#e5eee6;color:#205c46}.workspace-nav a:hover{background:#eaf1e9;text-decoration:none}
.scroll{overflow:auto}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:12px 8px;border-bottom:1px solid #edf0eb;font-size:13px}th{font-size:12px;color:var(--muted);font-weight:650}
.calendar{padding:0;overflow:hidden}.calendar .sectionhead{padding:20px 22px 0}.calendar-meta{padding:0 22px 12px}.calendar-scroll{overflow:auto;max-height:660px;border-top:1px solid var(--line)}.cal-grid{display:grid;grid-template-columns:58px repeat(7,minmax(108px,1fr));min-width:840px;position:relative}.cal-head{position:sticky;top:0;z-index:5;background:#fff;border-bottom:1px solid var(--line);border-right:1px solid var(--line);padding:10px 9px;min-height:57px}.cal-head.today{background:#e7f1e8}.cal-head b{display:block;font-size:17px;line-height:1.2}.cal-head small{font-size:12px}.axis{position:relative;background:#fff}.axis span{position:absolute;right:8px;transform:translateY(-50%);font-size:11px;color:var(--muted);white-space:nowrap}.daycol{position:relative;border-right:1px solid var(--line);background:repeating-linear-gradient(to bottom,#f7f8f5 0,#f7f8f5 25px,#e8ece6 25px,#e8ece6 26px);overflow:hidden}.work-band{position:absolute;inset-inline:0;background:repeating-linear-gradient(to bottom,#fff 0,#fff 25px,#edf0eb 25px,#edf0eb 26px);border-top:1px solid #d9e5d9;border-bottom:1px solid #d9e5d9}.booking,.block{position:absolute;left:4px;right:4px;border-radius:7px;padding:5px 7px;overflow:hidden;z-index:2;font-size:12px;line-height:1.24}.booking{background:#d9ebdf;border-left:3px solid #3e8767;color:#194b38}.booking b,.block b{display:block;white-space:normal;font-weight:650}.booking small{color:#3c6a54;font-size:11px}.block{background:#eee9df;border-left:3px solid #a6956e;color:#6f6041}.legend{display:flex;gap:15px;flex-wrap:wrap;font-size:12px;color:var(--muted)}.dot{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:5px;background:#d9ebdf}.dot.blocked{background:#d5c5a5}.dot.closed{background:#e8ece6}
.service-row{display:grid;grid-template-columns:minmax(160px,2fr) minmax(90px,1fr) minmax(90px,1fr) auto auto;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid #edf0eb}.service-row input{margin:0!important}.service-row.disabled{opacity:.68}.service-labels{font-size:12px;color:var(--muted);font-weight:650;padding:0 0 5px}.add-service{margin-top:14px;padding:12px 0}.add-service form{margin-top:12px}.checkline{display:flex;align-items:center;gap:7px;font-size:13px;white-space:nowrap}.checkline input{accent-color:var(--green);width:17px;height:17px}
.hours-wrap{overflow:auto;max-height:420px;border:1px solid var(--line);border-radius:10px;background:#fff}.hours-grid{display:grid;grid-template-columns:58px repeat(7,minmax(45px,1fr));min-width:435px;gap:1px;background:#e8ede5;user-select:none}.hours-head{position:sticky;top:0;z-index:3;padding:9px 3px;text-align:center;background:#fff;font-size:12px;font-weight:700}.hour-time{background:#fff;padding:3px 7px;text-align:right;font-size:11px;color:var(--muted);line-height:20px}.hour-cell{height:26px;border:0;border-radius:0;background:#f8f9f6;touch-action:none;padding:0;min-width:0;box-shadow:none;display:block;width:100%}.hour-cell[aria-pressed=true]{background:#86ba9b}.hour-cell:hover{outline:1px solid #24644e;outline-offset:-1px}.hours-controls{margin:12px 0}.notice{border-left:3px solid #d2ac64;background:#fbf7ee;padding:10px 12px;border-radius:6px;font-size:13px;margin:8px 0}.attention{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding:10px 0;border-bottom:1px solid #edf0eb}
details summary{cursor:pointer;font-weight:650;color:var(--ink)}details[open] summary{margin-bottom:12px}.splitfields{display:grid;grid-template-columns:1fr 1fr;gap:12px}.site-home{max-width:960px;margin:auto}.master-intro{max-width:760px;margin:auto}.steps{display:grid;gap:8px}.step{display:flex;align-items:flex-start;gap:12px;padding:13px 0;border-bottom:1px solid var(--line)}.step:last-child{border:0}.step-index{display:grid;place-items:center;width:32px;height:32px;border-radius:50%;background:var(--soft);color:var(--green);flex-shrink:0;font-weight:700}.step p{margin:3px 0 0}.progress{height:7px;background:#e3e9e0;border-radius:20px;overflow:hidden;margin:12px 0}.progress>span{display:block;background:var(--green);height:100%;border-radius:20px}.training-chat{padding:15px;background:#f0f5ef;border-radius:12px;display:grid;gap:10px;margin:16px 0}.chat-line{max-width:90%;padding:10px 14px;border-radius:12px;background:#fff;border:1px solid var(--line)}.chat-line.out{justify-self:end;background:#dfefdf}.option-form{display:grid;gap:8px}.option-form button{text-align:left;justify-content:flex-start;white-space:normal;font-size:14px}.progress-label{font-size:13px;color:var(--muted)}.colflow{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:18px;align-items:start}.colflow section{min-width:0}.formfoot{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-top:12px}
@media(max-width:1150px){.colflow{grid-template-columns:1fr}}
@media(max-width:900px){main{padding:20px 12px}.colflow{grid-template-columns:1fr}.topline{flex-wrap:wrap}.service-row{grid-template-columns:minmax(120px,2fr) minmax(65px,1fr) minmax(65px,1fr) auto auto;gap:6px}.service-row input{padding:8px!important}.service-row button{padding:8px}.calendar .sectionhead{padding:15px 15px 0}.calendar-meta{padding:0 15px 10px}}
@media(max-width:520px){section{padding:15px}.service-labels{display:none}.service-row{grid-template-columns:1fr 1fr}.service-row .service-name{grid-column:1/-1}.service-row .checkline{grid-column:1}.service-row .save{grid-column:2}.splitfields{grid-template-columns:1fr}.topline h1{letter-spacing:-.8px}.workspace-nav{margin-bottom:13px}}

.days{display:grid;grid-template-columns:repeat(7,1fr);gap:4px;padding:0 12px 12px}
.days button{padding:7px 0;display:block;background:#f6f3ef;color:#583442;font-size:12px}
.days button b{display:block;font-size:16px}
.days [aria-pressed=true],#hours-clear.armed{background:#722940;color:white}
#calendar [hidden],#hours [hidden]{display:none!important}
.single .cal-grid{grid-template-columns:54px 1fr;min-width:0}
.single .booking b{display:inline;margin:0 6px}
#hours .hours-grid{min-width:0;grid-template-columns:44px repeat(7,1fr)}
.hour-time{padding:4px 1px}.hour-cell{height:32px}
.hour-cell[aria-pressed=mixed]{background:repeating-linear-gradient(45deg,#86ba9b 0 4px,white 4px 8px)}
.hour-cell.gap{background:#ffe1c6}
#hours .hours-controls button{white-space:normal}
@media(pointer:coarse){.hour-cell{touch-action:pan-y;height:38px}}
"""

def page(title,body,master=False):
    root="/master" if master else "/"
    nav="Мой кабинет" if master else "Все студии"
    return HTMLResponse(f'<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{e(title)} · Мой администратор</title><style>{CSS}</style></head><body><header><a class="brand" href="{root}"><span class="brandmark" aria-hidden="true">✓</span>Мой администратор</a><a class="headlink" href="{root}">{nav}</a></header><main>{body}</main></body></html>')

DAYS=["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]
MONTHS=["января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря"]

def calendar(db,t,week):
    tid=t["id"];tz=ZoneInfo(t["timezone"]);today=utcnow().astimezone(tz).date()
    try:selected=datetime.fromisoformat(week).date() if week else today
    except ValueError:selected=today
    if not 1900<=selected.year<=2200:selected=today
    monday=selected-timedelta(days=selected.weekday());sunday=monday+timedelta(days=6)
    begin=datetime.combine(monday,time.min,tz);end=begin+timedelta(days=7)
    bookings=db.rows('SELECT a.id,a.service_name,a.price,a.peer,a.client_name,a.start,a."end",a.contact_ref,a.origin,a.outcome FROM appointments a WHERE a.tenant_id=? AND a.active=1 AND a.start<? AND a."end">? ORDER BY a.start',(tid,stamp(end),stamp(begin)))
    blocks=db.rows('SELECT id,start,"end",closed_day FROM blocks WHERE tenant_id=? AND start<? AND "end">? ORDER BY start',(tid,stamp(end),stamp(begin)))
    days=[monday+timedelta(days=i) for i in range(7)]
    from .portable import client_ref, OUTCOMES
    names={r["ref"]:r["name"] for r in db.rows("SELECT ref,name FROM contacts WHERE tenant_id=?",(tid,))}
    closed={r["closed_day"] for r in blocks if r["closed_day"]}
    blocks=[r for r in blocks if not r["closed_day"]]
    bands=[[] if str(d) in closed else work_windows(t,d) for d in days]
    # Show a compact working day but extend it for non-standard hours or bookings.
    low,high=8*60,20*60
    for i,d in enumerate(days):
        midnight=datetime.combine(d,time.min,tz)
        for a,b in bands[i]+[(parse_dt(r["start"]).astimezone(tz),parse_dt(r["end"]).astimezone(tz)) for r in bookings+blocks]:
            a,b=max(a,midnight),min(b,midnight+timedelta(days=1))
            if a<b:
                low=min(low,int((a-midnight).total_seconds()/3600)*60)
                high=max(high,min(1440,int(((b-midnight).total_seconds()+3599)//3600)*60))
    scale=52/60;height=(high-low)*scale
    def geometry(a,b,midnight):
        start=max(low,(a-midnight).total_seconds()/60);stop=min(high,(b-midnight).total_seconds()/60)
        if stop<=start:return None
        return f'top:{(start-low)*scale:.1f}px;height:{(stop-start)*scale:.1f}px'
    heads='<div class="cal-head"><small>Время</small></div>'+''.join(f'<div class="cal-head {"today" if d==today else ""}"><small>{DAYS[i]}</small><a href="/studio/{tid}/day?day={d}"><b>{d.day:02}.{d.month:02}</b>{" · Закрыто" if str(d) in closed else ""}</a></div>' for i,d in enumerate(days))
    axis=f'<div class="axis" style="height:{height}px">'+''.join(f'<span style="top:{(m-low)*scale:.1f}px">{hour_label(m)}</span>' for m in range(low,high,60))+'</div>'
    cols=[]
    for i,d in enumerate(days):
        midnight=datetime.combine(d,time.min,tz)
        segments=[]
        for a,b in bands[i]:
            g=geometry(a,b,midnight)
            if g:segments.append(f'<div class="work-band" style="{g}"></div>')
        for r in bookings+blocks:
            a,b=parse_dt(r["start"]).astimezone(tz),parse_dt(r["end"]).astimezone(tz)
            g=geometry(a,b,midnight)
            if not g:continue
            label=f'{a:%H:%M}–{b:%H:%M}'
            if "peer" in r:
                name=names.get(client_ref(r)) or r["client_name"] or ("VK "+str(r["peer"]) if r["peer"] else "Клиент")
                mark=OUTCOMES.get(r["outcome"],"")
                title=f'{name} · {mark} · {label} · {r["service_name"]} · {r["price"]} ₽'
                segments.append(f'<a class="booking" style="{g}" href="/studio/{tid}/booking/{r["id"]}" title="{e(title)}"><small>{label}</small><b>{e(name)} {mark}</b><small>{e(r["service_name"])} · {r["price"]} ₽</small></a>')
            else:segments.append(f'<a class="block" style="{g}" href="/studio/{tid}/block/{r["id"]}"><b>{label}</b>Закрыто</a>')
        cols.append(f'<div class="daycol" style="height:{height}px">{"".join(segments)}</div>')
    prev=selected-timedelta(days=7);nxt=selected+timedelta(days=7)
    title=f'{monday.day} {MONTHS[monday.month-1]} — {sunday.day} {MONTHS[sunday.month-1]} {sunday.year}'
    tabs="".join(f'<button type="button" aria-label="{d.day} {MONTHS[d.month-1]}" aria-pressed="false">{DAYS[i]}<b>{d.day}</b></button>' for i,d in enumerate(days))
    summary=f'За неделю по плану · {sum(r["price"] for r in bookings):,} ₽'.replace(","," ")
    outside=sum(not any(a<=parse_dt(r["start"]) and parse_dt(r["end"])<=b for day in bands for a,b in day) for r in bookings)
    warn=f'<p class="notice">Вне рабочего графика · {outside}. Записи сохранены, проверьте время с клиентами.</p>' if outside else ""
    return f'''<section id="calendar" class="calendar"><div class="sectionhead"><div><h2>Календарь записей</h2><p class="muted">{e(title)} · Записей · {len(bookings)}<br>{summary}</p></div><div class="row"><a class="btn" href="/studio/{tid}/booking/new">+ Запись</a><a class="btn secondary" href="/studio/{tid}/openings">Пост с окошками</a><button id="all-days" type="button" class="secondary">Вся неделя</button><a class="btn secondary" href="/studio/{tid}/block/new">Закрыть время</a><a class="btn secondary" href="?view=week&week={prev}#calendar" aria-label="Предыдущая неделя">←</a><a class="btn secondary" href="?week={today}#calendar">Сегодня</a><a class="btn secondary" href="?view=week&week={nxt}#calendar" aria-label="Следующая неделя">→</a><form method="get" action="/studio/{tid}#calendar" class="row"><label>Перейти к дате<input type="date" required name="week" value="{selected}" min="1900-01-01" max="2200-12-31"></label><button class="quiet">Показать</button></form></div></div><div class="calendar-meta legend"><span><i class="dot"></i>Запись</span><span><i class="dot blocked"></i>Закрыто мастером</span><span><i class="dot closed"></i>Нерабочее время</span></div>{warn}<div class="days" data-selected="{selected.weekday()}">{tabs}</div><div class="calendar-scroll"><div class="cal-grid">{heads}{axis}{"".join(cols)}</div></div></section>'''+DAY_SCRIPT

DAY_SCRIPT='''
<script>
(()=>{
 const root=document.querySelector('#calendar'),days=root.querySelector('.days');
 const week=root.querySelector('#all-days');
 function show(n){
   root.classList.toggle('single',n>=0);
   const date=root.querySelector('input[name=week]');date.value=date.defaultValue;
   if(n>=0){
     const current=new Date(date.value+'T00:00:00Z');
     current.setUTCDate(current.getUTCDate()+n-(current.getUTCDay()+6)%7);
     date.value=current.toISOString().slice(0,10);
   }
   for(const [i,link] of [...root.querySelectorAll('a[href*="view="]')].entries()){
     let target=new Date(date.value+'T00:00:00Z');
     target.setUTCDate(target.getUTCDate()+(i===0?-7:7));
     link.href='?view='+(n>=0?'day':'week')+'&week='+target.toISOString().slice(0,10)+'#calendar';
   }
   week.setAttribute('aria-pressed',String(n<0));
   [...days.children].forEach((b,i)=>b.setAttribute('aria-pressed',String(n===i)));
   for(const sel of ['.cal-head:not(:first-child)','.daycol']){
     root.querySelectorAll(sel).forEach((x,i)=>x.hidden=n>=0&&i!==n);
   }
 }
 [...days.children].forEach((b,i)=>b.onclick=()=>show(i));
 week.onclick=()=>show(-1);
 show(matchMedia('(max-width: 860px)').matches || (new URLSearchParams(location.search).has('week')&&new URLSearchParams(location.search).get('view')!=='week') ? +days.dataset.selected : -1);
})();
</script>'''

def services_panel(db,t,hidden):
    tid=t["id"]
    rows=[]
    for s in db.rows("SELECT id,name,price,minutes,active FROM services WHERE tenant_id=? ORDER BY active DESC,id",(tid,)):
        rows.append(f'''<form class="service-row {"disabled" if not s["active"] else ""}" method="post" action="/studio/{tid}/service/{s["id"]}">{hidden}<input class="service-name" name="name" aria-label="Услуга" value="{e(s["name"])}" required><input name="price" aria-label="Цена в рублях" value="{s["price"]}" type="number" min="0" required><input name="minutes" aria-label="Длительность в минутах" value="{s["minutes"]}" type="number" min="15" max="720" required><label class="checkline"><input type="checkbox" name="active" value="1" {"checked" if s["active"] else ""}>Доступна</label><button class="quiet save">Сохранить</button></form>''')
    return f'''<section id="services"><div class="sectionhead"><h2>Услуги и цены</h2><a href="/studio/{tid}/import?kind=services">Загрузить прайс</a><span class="muted">{len(rows)} услуг</span></div><div class="service-row service-labels"><span>Услуга</span><span>Цена, ₽</span><span>Мин.</span><span>В продаже</span><span></span></div>{"".join(rows) or '<p class="muted">Добавьте первую услугу.</p>'}<details class="add-service"><summary>＋ Добавить услугу</summary><form method="post" action="/studio/{tid}/service">{hidden}<label>Название<input name="name" required></label><div class="splitfields"><label>Цена, ₽<input name="price" type="number" min="0" required></label><label>Длительность, мин.<input name="minutes" type="number" min="15" max="720" value="60" required></label></div><button>Добавить</button></form></details></section>'''

HOURS_SCRIPT="""
<script>
(()=>{const grid=document.getElementById('hours-grid'),form=document.getElementById('hours-form'),field=document.getElementById('hours-json');if(!grid)return;
const get=id=>document.getElementById('hours-'+id);
const original=JSON.parse(field.value),cells=[...grid.querySelectorAll('.hour-cell')],map=new Map(cells.map(c=>[c.dataset.day+':'+c.dataset.slot,c]));
let paint=null,last=null,armed=false,touch=false;
const minutes=t=>{let [h,m]=t.split(':');return +h*60+Number(m)};
const fmt=m=>String(Math.floor(m/60)).padStart(2,'0')+':'+String(m%60).padStart(2,'0');
const week=Array.from({length:7},(_,i)=>{
 const day=new Uint8Array(1440),raw=original[i]||[];
 for(const [a,b] of (typeof raw[0]==='string'?[raw]:raw))day.fill(1,minutes(a),minutes(b));
 return day;
});
const saved=week.map(d=>d.slice());
function disarm(){
 armed=false;get('clear').classList.remove('armed');get('clear').textContent='Очистить неделю';
}
function redraw(){
 disarm();
 week.forEach((day,d)=>{
  const first=day.indexOf(1),end=day.lastIndexOf(1);
  for(let s=0;s<48;s++){
   const c=map.get(d+':'+s),part=day.subarray(s*30,s*30+30);
   const state=!part.includes(1)?'false':part.includes(0)?'mixed':'true';
   c.setAttribute('aria-pressed',state);
   c.classList.toggle('gap',state==='false'&&first>=0&&s*30>first&&s*30<end);
  }
 });
 get('status').textContent=week.some((d,i)=>d.some((v,j)=>v!==saved[i][j]))?'Есть несохранённые изменения':'';
}
function set(c,v){const start=+c.dataset.slot*30;week[c.dataset.day].fill(+v,start,start+30);}
function stroke(c){if(!c||paint===null)return;const y=Number(c.dataset.slot),x=Number(c.dataset.day);if(last){let n=Math.max(Math.abs(y-last.y),Math.abs(x-last.x),1);for(let i=1;i<=n;i++){let yy=Math.round(last.y+(y-last.y)*i/n),xx=Math.round(last.x+(x-last.x)*i/n);set(map.get(xx+':'+yy),paint);}}else set(c,paint);last={x,y};redraw();}
grid.addEventListener('pointerdown',ev=>{const c=ev.target.closest('.hour-cell');touch=ev.pointerType==="touch";if(touch||!c||ev.button!==0)return;ev.preventDefault();paint=c.getAttribute('aria-pressed')!=='true';last=null;stroke(c);});
window.addEventListener('pointermove',ev=>{if(paint===null)return;const c=document.elementFromPoint(ev.clientX,ev.clientY)?.closest('.hour-cell');if(c&&grid.contains(c))stroke(c);});
function stop(){paint=null;last=null;}window.addEventListener('pointerup',stop);window.addEventListener('pointercancel',stop);window.addEventListener('blur',stop);
grid.addEventListener('click',ev=>{const c=ev.target.closest('.hour-cell');if(c&&(ev.detail===0||touch)){set(c,c.getAttribute('aria-pressed')!=='true');redraw();}});
function range(){
 const a=+get('from').value,b=+get('to').value;
 if(a>=b)get('to').value=a+1;
 grid.querySelectorAll('[data-slot]').forEach(x=>x.hidden=+x.dataset.slot<a||+x.dataset.slot>=+get('to').value);
}
get('from').onchange=get('to').onchange=range;
get('all').onclick=()=>{get('from').value=0;get('to').value=48;range()};
get('reset').onclick=()=>{week.forEach((day,i)=>day.set(saved[i]));redraw()};
get('lunch').onclick=()=>{
 const a=+get('begin').value,b=+get('end').value;
 if(a>=b){get('status').textContent='Конец обеда должен быть позже начала';return}
 week.forEach(day=>day.fill(0,a*30,b*30));redraw();
};
get('clear').onclick=()=>{
 if(!armed){armed=true;get('clear').classList.add('armed');get('clear').textContent='Нажмите ещё раз, чтобы очистить';get('status').textContent='Удалить все рабочие часы за неделю?';return}
 week.forEach(day=>day.fill(0));redraw();
};
form.addEventListener('submit',()=>{
 const hours={};
 week.forEach((d,i)=>{
   let start=null;
   for(let m=0;m<=1440;m++){
     if(d[m]&&start===null)start=m;
     if(!d[m]&&start!==null){(hours[i]??=[]).push([fmt(start),fmt(m)]);start=null}
   }
 });
 field.value=JSON.stringify(hours);
});
range();redraw();
})();
</script>
"""

def hours_panel(t,hidden):
    hours=json.loads(t["hours"]);cells=['<div class="hours-head">Время</div>']+[f'<div class="hours-head">{d}</div>' for d in DAYS]
    for slot in range(48):
        a=slot*30;b=a+30
        cells.append(f'<div class="hour-time" data-slot="{slot}">{hour_label(a)}</div>')
        for day in range(7):
            on=any(minute_of_day(s)<b and minute_of_day(z)>a for s,z in intervals_for(hours,day))
            cells.append(f'<button type="button" class="hour-cell" aria-pressed="{str(on).lower()}" aria-label="{DAYS[day]} {hour_label(a)}–{hour_label(b)}" data-day="{day}" data-slot="{slot}"></button>')
    def choice(key,label,selected,start):
        opts="".join(f'<option value="{i}" {"selected" if i==selected else ""}>{hour_label(i*30)}</option>' for i in range(start,48+start))
        return f'<label>{label}<select id="hours-{key}">{opts}</select></label>'
    spans=[(minute_of_day(a),minute_of_day(b)) for i in range(7) for a,b in intervals_for(hours,i)]
    lo=min([16]+[a//30 for a,b in spans])
    hi=max([42]+[(b+29)//30 for a,b in spans])
    return f'''<section id="hours"><div class="sectionhead"><h2>Рабочие часы</h2><span class="pill">30 мин.</span></div><p class="muted">Нажимайте на ячейки или ведите мышью. Зелёный — приём, персиковый — перерыв, полоски — неполные полчаса. Видимые часы не меняют график.</p><form method="post" id="hours-form" action="/studio/{t["id"]}/hours">{hidden}<input type="hidden" id="hours-json" name="hours_json" value="{e(json.dumps(hours))}"><input type="hidden" name="previous" value="{e(t['hours'])}"><div class="row">{choice("from","Показать с",lo,0)}{choice("to","До",hi,1)}<button id="hours-all" type="button" class="quiet">Все 24 часа</button></div><div class="hours-wrap"><div id="hours-grid" class="hours-grid">{"".join(cells)}</div></div><div class="row hours-controls"><details><summary>Обед во все рабочие дни</summary><div class="row">{choice("begin","С",24,0)}{choice("end","До",26,1)}<button type="button" class="quiet" id="hours-lunch">Закрыть время</button></div></details></div>
<div class="row hours-controls"><button type="button" class="secondary" id="hours-clear">Очистить неделю</button><button type="button" class="quiet" id="hours-reset">Отменить правки</button></div><div role="status" id="hours-status"></div><div class="formfoot"><small>Существующие записи не отменяются.</small><button>Сохранить часы</button></div></form>{HOURS_SCRIPT}</section>'''
