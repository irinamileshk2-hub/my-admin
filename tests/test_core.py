import json
import re
import os
import tempfile
import uuid
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from app.store import Store, utcnow, stamp
from app.agent import Agent, Decision
from app.vk import receive, drain_inbox, drain_outbox, reminders, api, VKError, vk_hint
from app.main import create_app

class Core(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        dsn=os.getenv("TEST_DATABASE_URL")
        if dsn:
            import psycopg
            from psycopg import sql
            self.schema="test_"+uuid.uuid4().hex
            with psycopg.connect(dsn,autocommit=True) as conn:
                conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
            self.db=Store(dsn,self.schema)
        else:
            self.schema=None
            self.db=Store(Path(self.temp.name)/"db.sqlite")
        self.hours={str(i):["09:00","20:00"] for i in range(7)}
        self.tid=self.db.create(111,"Первый",owner_id=999,hours=self.hours)
        self.second=self.db.create(222,"Второй",hours=self.hours)
        self.db.service(self.tid,"Маникюр",1800,90)
        self.db.service(self.second,"Ресницы",2500,60)
        self.sid=self.db.services(self.tid)[0]["id"]
        self.sid2=self.db.services(self.second)[0]["id"]
        self.day=(utcnow().astimezone(ZoneInfo("Asia/Krasnoyarsk")).date()+timedelta(days=2)).isoformat()
        self.start=self.day+"T10:00+07:00"
    def tearDown(self):
        if self.schema:
            import psycopg
            from psycopg import sql
            with psycopg.connect(self.db.path,autocommit=True) as conn:
                conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))
        self.temp.cleanup()
    def plan(self,tid,peer,service_id,start=None):
        s=next(s for s in self.db.services(tid) if s["id"]==service_id)
        with self.db.tx(True) as c:return self.db.propose(c,tid,peer,{"kind":"book","service_id":service_id,"start":start or self.start,"price":s["price"],"minutes":s["minutes"]})
    def confirm(self,tid,peer,nonce):
        with self.db.tx(True) as c:return self.db.confirm(c,tid,peer,nonce)
    def book(self,tid=None,peer=1,sid=None):
        tid=tid or self.tid;sid=sid or self.sid
        return self.confirm(tid,peer,self.plan(tid,peer,sid))
    def active(self,tid=None):
        return self.db.rows("SELECT * FROM appointments WHERE active=1 AND tenant_id=?",(tid or self.tid,))
    def master_profile(self,name="Мастер Анна"):
        from app.onboarding import Profile
        return Profile(name=name,timezone="Asia/Krasnoyarsk",services=[{"name":"Маникюр","price":1700,"minutes":60}],
                       hours={str(i):[["09:00","20:00"]] for i in range(7)})
    def master_client(self,kind="pilot"):
        from app import access
        raw=access.invite(self.db,kind)
        client=TestClient(create_app(self.db,False,public_only=True),base_url="https://testserver")
        self.assertEqual(client.get("/join/"+raw).status_code,200)
        csrf=client.cookies[access.FORM_COOKIE]
        response=client.post("/join/"+raw,data={"csrf_token":csrf,"profile_json":self.master_profile().model_dump_json(),
          "password":"test-password-123","vk_group":"vk.ru/club333","vk_profile":"https://vk.ru/id999"},follow_redirects=False)
        self.assertEqual(response.status_code,303,response.text)
        self.assertIn("Secure",response.headers["set-cookie"])
        self.assertEqual(response.headers["location"],"/master")
        account=access.session(self.db,client.cookies[access.COOKIE])
        return client,account,raw

    def desk(self):
        env=patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"})
        env.start()
        self.addCleanup(env.stop)
        client=TestClient(create_app(self.db,False))
        client.auth=("admin","operator-pass")
        self.path=f"/studio/{self.tid}"
        self.csrf=re.search(r'name="csrf_token" value="([^"]+)"',client.get(self.path).text).group(1)
        return client

    def test_export_reopen_tenant_scope_and_safe_text(self):
        from app import onboarding,manual
        from openpyxl import load_workbook
        from io import BytesIO
        client,a,_=self.master_client()
        tid=onboarding.connect(self.db,a["draft_id"],"333",999,"SECRET-KEY")
        sid=self.db.services(tid)[0]["id"]
        manual.add(self.db,tid,sid,self.day+"T10:00","=2+3",phone="+79001234567")
        manual.add(self.db,self.second,self.sid2,self.day+"T10:00","Чужая")
        url=f"/studio/{tid}"
        response=client.get(url+"/data.xlsx")
        self.assertEqual(response.status_code,200)
        wb=load_workbook(BytesIO(response.content))
        self.assertEqual(len(wb.sheetnames),9)
        self.assertEqual(wb["Клиенты"]["B2"].data_type,"s")
        self.assertEqual(wb["Клиенты"]["C2"].value,"+79001234567")
        self.assertEqual(wb["Записи"]["E2"].value.hour,10)
        self.assertEqual(wb["Записи"].max_row,2)
        self.assertEqual(wb["Графики"].max_row,15)
        data=str([list(w.values) for w in wb])
        for secret in ("SECRET-KEY","Чужая",a["csrf"]):self.assertNotIn(secret,data)
        for path in ("data.xlsx","offers","clients","day","waiting"):
            self.assertEqual(client.get(f"/studio/{self.second}/"+path).status_code,404)
            self.assertEqual(client.get(url+"/"+path).status_code,200)

    def test_promotion_quote_price_lock_and_expiry(self):
        from app import manual
        client=self.desk()
        url=self.path+"/offers"
        data=dict(sid=self.sid,amount=900,first=self.day,last=self.day,csrf_token=self.csrf)
        self.assertEqual(client.post(url,data=data).status_code,200)
        self.assertEqual(client.post(url,data=data).status_code,409)
        self.assertEqual(client.post(url,data=dict(data,csrf_token="x")).status_code,403)
        self.assertEqual(client.post(url,data=dict(data,sid=self.sid2)).status_code,400)
        a=Agent(self.db,Mock(return_value=Decision(kind="book",service_id=self.sid,start=self.start)))
        a.process(self.tid,4,"В 10","discount")
        pending=self.db.rows("SELECT * FROM pending")[0]
        self.assertEqual(json.loads(pending["action"])["price"],900)
        self.assertIn("900 ₽",client.get(self.path+"/openings?day="+self.day).text)
        aid=manual.add(self.db,self.tid,self.sid,self.day+"T13:00","Анна")
        self.assertEqual(self.active()[0]["price"],900)
        oid=self.db.rows("SELECT id FROM offers")[0]["id"]
        client.post(url+f"/{oid}/off",data={"csrf_token":self.csrf})
        self.assertFalse(self.confirm(self.tid,4,pending["nonce"])[1])
        manual.change(self.db,self.tid,aid,self.day+"T14:00")
        self.assertEqual(self.active()[0]["price"],900)

    def test_waiting_refresh_and_contacts(self):
        from app import manual
        client=self.desk()
        url=self.path+"/waiting"
        data=dict(sid=self.sid,contact="+7900",name="Анна",wanted=self.day,earliest="10:00",latest="10:30",csrf_token=self.csrf)
        self.assertIn("Можно предложить 10:00",client.post(url,data=data).text)
        self.assertEqual(client.post(url,data=dict(data,sid=self.sid2)).status_code,400)
        aid=manual.add(self.db,self.tid,self.sid,self.day+"T10:00","Анна",phone="007")
        self.assertIn("Время пока занято",client.get(url).text)
        manual.change(self.db,self.tid,aid)
        self.assertIn("Можно предложить 10:00",client.get(url).text)
        ref=f"m{aid}"
        self.assertIn("007",client.get(self.path+"/clients/"+ref).text)
        response=client.post(self.path+"/clients/"+ref,data=dict(name="Аня",note="<script>private",csrf_token=self.csrf))
        self.assertIn("&lt;script&gt;private",response.text)
        self.assertIn("Аня",client.get(self.path+"/booking/new?ref="+ref).text)
        another=manual.add(self.db,self.tid,self.sid,self.day+"T14:00","Анна",repeat=aid)
        self.assertIn("Аня",client.get(self.path+"/day?day="+self.day).text)
        attendance=self.path+f"/booking/{another}/attendance"
        self.assertEqual(client.post(attendance,data=dict(outcome="attended",csrf_token=self.csrf)).status_code,409)
        with self.db.tx(True) as c:
            c.execute('UPDATE appointments SET start=?,"end"=? WHERE id=?',(stamp(utcnow()-timedelta(hours=3)),stamp(utcnow()-timedelta(hours=1)),another))
        self.assertIn("Пришёл",client.post(attendance,data=dict(outcome="attended",csrf_token=self.csrf)).text)
        self.assertIn("Посещений · 1",client.get(self.path+"/clients").text)

    def test_waiting_only_closes_on_success(self):
        from app import manual
        client=self.desk()
        client.post(self.path+"/waiting",data=dict(sid=self.sid,name="Саша",contact="12345678",wanted=self.day,
            earliest="10:00",latest="10:30",csrf_token=self.csrf))
        wid=self.db.rows("SELECT id FROM waiting")[0]["id"]
        self.assertIn("12345678",client.get(self.path+f"/booking/new?wid={wid}").text)
        self.assertTrue(self.book()[1])
        with self.assertRaises(ValueError):manual.add(self.db,self.tid,self.sid,self.day+"T10:00","Саша",wid=wid)
        self.assertFalse(self.db.rows("SELECT closed FROM waiting")[0]["closed"])
        manual.change(self.db,self.tid,self.active()[0]["id"])
        manual.add(self.db,self.tid,self.sid,self.day+"T10:00","Саша",wid=wid)
        self.assertTrue(self.db.rows("SELECT closed FROM waiting")[0]["closed"])

    def test_discount_multiple_dates_and_history(self):
        client=self.desk()
        client.post(self.path+"/offers",data=dict(sid=self.sid,amount=1000,first=self.day,last=self.day,csrf_token=self.csrf))
        other=(utcnow().astimezone(ZoneInfo("Asia/Krasnoyarsk")).date()+timedelta(days=4)).isoformat()
        model=Mock(return_value=Decision(kind="book_many",bookings=[{"service_id":self.sid,"start":self.start},
                              {"service_id":self.sid,"start":other+"T10:00+07:00"}]))
        agent=Agent(self.db,model)
        agent.process(self.tid,5,"Две процедуры","multi-offer")
        nonce=self.db.rows("SELECT nonce FROM pending WHERE peer=5")[0]["nonce"]
        self.assertTrue(self.confirm(self.tid,5,nonce)[1])
        self.assertEqual(sorted(r["price"] for r in self.active()),[1000,1800])
        client.post(self.path+"/hours",data=dict(hours_json="{}",csrf_token=self.csrf))
        self.assertEqual(json.loads(self.db.rows("SELECT hours FROM schedule_history")[0]["hours"]),self.hours)

    def test_master_public_signup_and_operator_invitation(self):
        from app import access
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass","PUBLIC_BASE_URL":"https://master.example.ru"}):
            operator=TestClient(create_app(self.db,False))
            operator.auth=("admin","operator-pass")
            response=operator.get("/")
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',response.text)[1]
            r=operator.post("/master-admin/invites",data={"kind":"test","label":"Анна","csrf_token":csrf})
            self.assertEqual(r.status_code,200)
            self.assertRegex(r.text,r'https://master.example.ru/join/[A-Za-z0-9_-]{43}')
            self.assertIn("Анна",operator.get("/master-admin/invites").text)
        before=len(self.db.rows("SELECT * FROM tenants"))
        public,a,raw=self.master_client("test")
        self.assertIn("Мастер Анна",public.get("/master").text)
        self.assertIn(a["login"],public.get("/master").text)
        self.assertEqual(a["kind"],"test")
        self.assertIsNone(a["tenant_id"])
        self.assertEqual(before,len(self.db.rows("SELECT * FROM tenants")))
        self.assertEqual(public.get("/join/"+raw).status_code,404)
        self.assertEqual(public.get("/master-admin/invites").status_code,404)
        self.assertEqual(public.get("/onboarding/new").status_code,404)
        self.assertEqual(public.get("/studio/"+str(self.tid)).status_code,404)
        self.assertNotIn(raw,str(self.db.rows("SELECT * FROM master_invites")))
        self.assertNotIn("test-password-123",str(self.db.rows("SELECT * FROM master_accounts")))
        self.assertNotIn(public.cookies[access.COOKIE],str(self.db.rows("SELECT * FROM master_sessions")))
        self.assertEqual(public.get("/master").headers["cache-control"],"no-store")
        self.assertEqual(public.post("/master/profile",data={"csrf_token":"wrong","profile_json":self.master_profile().model_dump_json(),"vk_profile":"id999"}).status_code,403)
        self.assertEqual(public.post("/master/profile",data={"csrf_token":a["csrf"],"profile_json":self.master_profile("Обновлено").model_dump_json(),"vk_profile":"id999"}).status_code,200)
        self.assertIn("Обновлено",public.get("/master").text)
        self.assertEqual(public.post("/master/logout",data={"csrf_token":a["csrf"]}).status_code,200)
        self.assertEqual(public.get("/master",follow_redirects=False).status_code,303)
        csrf=public.cookies[access.FORM_COOKIE]
        self.assertEqual(public.post("/master/login",data={"csrf_token":csrf,"login":a["login"],"password":"wrong-password"}).status_code,401)
        self.assertEqual(public.post("/master/login",data={"csrf_token":csrf,"login":a["login"],"password":"test-password-123"}).status_code,200)
        self.assertIn("Обновлено",public.get("/master").text)

    def test_master_studio_isolation_and_owner_permissions(self):
        from app import onboarding as ob
        first,a,_=self.master_client()
        second,b,_=self.master_client()
        ta=ob.connect(self.db,a["draft_id"],"333",999,"PRIVATE-A")
        tb=ob.connect(self.db,b["draft_id"],"444",888,"PRIVATE-B")
        p=first.get(f"/studio/{ta}")
        self.assertEqual(p.status_code,200)
        self.assertIn("Календарь",p.text)
        self.assertNotIn("PRIVATE-A",p.text)
        self.assertNotIn("Ключ VK",p.text)
        self.assertNotIn("Все студии",p.text)
        self.assertNotIn("Техническая диагностика",p.text)
        for path in ("","/dialogs","/openings","/booking/new","/block/new","/booking/1","/block/1"):
            self.assertEqual(first.get(f"/studio/{tb}{path}").status_code,404,path)
        forms={"/faq":{"faq":" чужое"},"/hours":{"hours_json":"{}"},"/service":{"name":"Педикюр","price":1500,"minutes":60},
               "/service/1":{"name":"test","price":10,"minutes":60},"/booking/new":{"service_id":1,"start":self.start},
               "/booking/1/move":{"start":self.start},"/booking/1/cancel":{"confirmed":1},"/block/new":{"start":self.start,"end":self.start},
               "/block/1/open":{},"/resume":{"peer":999},"/gap-reviewed":{"gap_at":"x"},"/inbox/1/review":{},"/outbox/1/review":{"confirmed":1}}
        for path,data in forms.items():
            self.assertEqual(first.post(f"/studio/{tb}{path}",data={**data,"csrf_token":a["csrf"]}).status_code,404,path)
        for path in ("/settings","/vk-settings","/vk-check"):
            with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
                self.assertEqual(first.post(f"/studio/{ta}{path}",data={"csrf_token":a["csrf"]},auth=("admin","operator-pass")).status_code,404)
        self.assertEqual(first.post(f"/studio/{ta}/faq",data={"faq":"Мои знания","csrf_token":b["csrf"]}).status_code,403)
        self.assertEqual(first.post(f"/studio/{ta}/faq",data={"faq":"Мои знания","csrf_token":a["csrf"]}).status_code,200)
        self.assertEqual(self.db.tenant(ta)["faq"],"Мои знания")
        self.assertNotEqual(self.db.tenant(tb)["faq"],"Мои знания")
        foreign_sid=self.db.services(tb)[0]["id"]
        self.assertEqual(first.post(f"/studio/{ta}/service/{foreign_sid}",data={"csrf_token":a["csrf"],"name":"x","price":0,"minutes":60}).status_code,404)
        self.assertEqual(second.get(f"/studio/{ta}").status_code,404)
        self.assertEqual(second.get(f"/studio/{tb}").status_code,200)
        # The operator-only interface still works with its original Basic credentials.
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
            op=TestClient(create_app(self.db,False))
            self.assertEqual(op.get(f"/studio/{ta}",auth=("admin","operator-pass")).status_code,200)

    def test_master_training_and_real_notification_gate(self):
        from app import access,onboarding as ob,master
        client,a,_=self.master_client()
        counts=lambda: [len(self.db.rows("SELECT * FROM "+x)) for x in ("appointments","outbox","metrics")]
        before=counts()
        self.assertEqual(client.post("/master/learn",data={"step":0,"choice":"promise","csrf_token":a["csrf"]}).status_code,200)
        self.assertEqual(access.session(self.db,client.cookies[access.COOKIE])["training_step"],0)
        for i,lesson in enumerate(master.LESSONS):
            self.assertEqual(client.post("/master/learn",data={"step":i,"choice":lesson[4],"csrf_token":a["csrf"]}).status_code,200)
        self.assertIn("Вы готовы",client.get("/master/learn").text)
        self.assertEqual(access.session(self.db,client.cookies[access.COOKIE])["training_step"],len(master.LESSONS))
        self.assertEqual(before,counts())
        self.assertEqual(client.post("/master/notification",data={"csrf_token":a["csrf"]}).status_code,409)
        tid=ob.connect(self.db,a["draft_id"],"333",999,"token")
        self.assertEqual(client.post("/master/notification",data={"csrf_token":a["csrf"]}).status_code,409)
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=1 WHERE id=?",(tid,))
        self.assertTrue(receive(self.db,self.db.tenant(tid),[],"123"))
        self.assertIn("Подключён",client.get("/master").text)
        for _ in range(2):
            self.assertEqual(client.post("/master/notification",data={"csrf_token":a["csrf"]}).status_code,200)
        notices=self.db.rows("SELECT * FROM outbox WHERE tenant_id=?",(tid,))
        # At most one test notification per minute.
        self.assertLessEqual(len(notices),2)
        self.assertTrue(all(n["peer"]==999 for n in notices))
        self.assertEqual(client.post("/master/notification/verified",data={"csrf_token":a["csrf"]}).status_code,409)
        with self.db.tx(True) as c:c.execute("UPDATE outbox SET sent=1 WHERE tenant_id=?",(tid,))
        self.assertEqual(client.post("/master/notification/verified",data={"csrf_token":a["csrf"]}).status_code,200)
        self.assertIn("Уведомления проверены",client.get("/master").text)

    def test_master_access_lifecycle_and_one_use(self):
        from app import access,onboarding as ob
        raw=access.invite(self.db)
        def create(_):
            try:return access.redeem(self.db,raw,"test-password-123",self.master_profile(),vk_profile="id999")
            except ValueError:return None
        with ThreadPoolExecutor(max_workers=2) as pool:sessions=list(pool.map(create,range(2)))
        self.assertEqual(sum(bool(x) for x in sessions),1)
        old=next(x for x in sessions if x)
        a=access.session(self.db,old)
        self.assertIsNone(access.login(self.db,a["login"],"wrong-password"))
        self.assertTrue(access.login(self.db,a["login"],"test-password-123"))
        reset=access.invite(self.db,draft_id=a["draft_id"],purpose="reset")
        next_reset=access.invite(self.db,draft_id=a["draft_id"],purpose="reset")
        self.assertIsNone(access.inspect_invite(self.db,reset))
        new=access.redeem(self.db,next_reset,"new-password-456")
        self.assertIsNone(access.session(self.db,old))
        self.assertIsNone(access.login(self.db,a["login"],"test-password-123"))
        self.assertEqual(access.session(self.db,new)["login"],a["login"])
        access.disable(self.db,a["draft_id"])
        self.assertIsNone(access.session(self.db,new))
        self.assertIsNone(access.login(self.db,a["login"],"new-password-456"))
        expired=access.invite(self.db)
        with self.db.tx(True) as c:c.execute("UPDATE master_invites SET expires=? WHERE token_hash=?",(stamp(utcnow()-timedelta(days=1)),access.digest(expired)))
        self.assertIsNone(access.inspect_invite(self.db,expired))
        did=ob.save(self.db,self.master_profile(),"pilot")
        activation=access.invite(self.db,draft_id=did,purpose="activate")
        activated=access.redeem(self.db,activation,"another-password")
        self.assertEqual(access.session(self.db,activated)["draft_id"],did)
        access.logout(self.db,activated)
        self.assertIsNone(access.session(self.db,activated))

    def test_lead_to_account_with_and_without_settings(self):
        from app import pilot,access
        admin=self.desk()
        for attached in (False,True):
            client=TestClient(create_app(self.db,False,public_only=True),base_url="https://testserver")
            home=client.get("/")
            self.assertIn("Ваши данные всегда ваши",home.text)
            owner="id773" if attached else "id774"
            data=dict(name="Лена",specialty=pilot.SPECIALTIES[1],csrf_token=client.cookies[pilot.LEAD_COOKIE],
                      vk_profile=f"https://m.vk.com/{owner}?from=test",vk_group="@club012")
            if attached:data["trial_profile"]=self.master_profile().model_dump_json()
            headers={"accept":"application/json"}
            bad=client.post("/request",data=dict(data,vk_profile="bad / url"),headers=headers)
            self.assertEqual(bad.status_code,400)
            self.assertIn("личную страницу",bad.json()["detail"])
            self.assertTrue(client.post("/request",data=data,headers=headers).json()["saved"])
            lead=self.db.rows("SELECT * FROM pilot_leads WHERE contact_key=?",(owner,))[0]
            link=f'/master-admin/leads/{lead["id"]}/invite'
            self.assertEqual(client.post(link,data={"csrf_token":self.csrf}).status_code,404)
            response=admin.post(link,data={"csrf_token":self.csrf})
            path=re.search(r'/join/[a-zA-Z0-9_-]+',response.text).group()
            view=client.get(path)
            self.assertEqual(view.status_code,200)
            args=dict(password="test-strong-phrase",csrf_token=client.cookies[access.FORM_COOKIE])
            if attached:
                self.assertNotIn('id="questionnaire"',view.text)
            else:
                self.assertIn("https://vk.com/"+owner,view.text)
                self.assertIn("club012",view.text)
                args.update(profile_json=self.master_profile().model_dump_json(),vk_group="club012",vk_profile=lead["vk_profile"])
            self.assertEqual(client.post(path,data=args,follow_redirects=False).status_code,303)
            account=access.session(self.db,client.cookies[access.COOKIE])
            self.assertEqual(account["vk_profile"],"https://vk.com/"+owner)
            self.assertEqual(account["vk_group"],"club012")
            self.assertEqual(self.db.rows("SELECT draft_id FROM pilot_leads WHERE id=?",(lead["id"],))[0]["draft_id"],account["draft_id"])
            self.assertEqual(client.get(path).status_code,404)
        self.assertEqual(len(self.db.rows("SELECT id FROM onboarding")),2)

    def test_reissue_or_close_invalidates_unused_lead_invitation(self):
        from app import pilot,access
        client=self.desk()
        pilot.save_lead(self.db,"Мария",pilot.SPECIALTIES[2],"@master","")
        lid=self.db.rows("SELECT id FROM pilot_leads")[0]["id"]
        first=access.invite(self.db,lead_id=lid)
        second=access.invite(self.db,lead_id=lid)
        self.assertIsNone(access.inspect_invite(self.db,first))
        self.assertTrue(access.inspect_invite(self.db,second))
        client.post(f"/master-admin/leads/{lid}",data={"status":"closed","csrf_token":self.csrf})
        self.assertIsNone(access.inspect_invite(self.db,second))
        with self.assertRaises(ValueError):access.invite(self.db,lead_id=lid)

    def test_public_landing_and_lead_lifecycle(self):
        from app import pilot
        public=TestClient(create_app(self.db,False,public_only=True),base_url="https://testserver")
        operator=TestClient(create_app(self.db,False))
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
            operator.auth=("admin","operator-pass")
            root=public.get("/")
            self.assertEqual(root.status_code,200)
            self.assertIn("Попробовать бесплатно",root.text)
            self.assertIn("Примеры работы помощника",root.text)
            self.assertEqual(public.get("/health").json()["service"],"my-admin-public")
            self.assertEqual(operator.get("/health").json()["service"],"my-admin-operator")
            data={"name":"Анна <script>","specialty":pilot.SPECIALTIES[0],
                  "vk_profile":"https://vk.ru/id123","vk_group":"vk.ru/club321",
                  "csrf_token":public.cookies[pilot.LEAD_COOKIE]}
            self.assertEqual(public.post("/request",data={**data,"csrf_token":"wrong"}).status_code,403)
            self.assertEqual(public.post("/request",data={**data,"vk_profile":"https://example.com/fake"}).status_code,400)
            self.assertIn("Заявка принята",public.post("/request",data=data).text)
            self.assertEqual(public.post("/request",data={**data,"vk_profile":"123"}).status_code,200)
            self.assertEqual(public.post("/request",data={**data,"vk_profile":"id234","website":"spam"}).status_code,200)
            rows=self.db.rows("SELECT * FROM pilot_leads")
            self.assertEqual(len(rows),1)
            self.assertEqual(len(self.db.rows("SELECT * FROM onboarding")),0)
            self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),0)
            page=operator.get("/master-admin/leads")
            self.assertIn("Анна &lt;script&gt;",page.text)
            self.assertNotIn("Анна <script>",page.text)
            self.assertEqual(public.get("/master-admin/leads").status_code,404)
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',page.text)[1]
            self.assertEqual(operator.post(f'/master-admin/leads/{rows[0]["id"]}',data={"csrf_token":csrf,"status":"contacted"}).status_code,200)
            self.assertEqual(self.db.rows("SELECT status FROM pilot_leads")[0]["status"],"contacted")
            self.assertEqual(public.get("/").status_code,200)
            self.assertNotIn("id123",public.get("/").text)

    def test_pilot_feedback_private_review_and_dedup(self):
        from app import access
        client,a,_=self.master_client()
        other,b,_=self.master_client()
        data={"csrf_token":a["csrf"],"kind":"problem","body":"Не получилась запись <тест>"}
        self.assertEqual(client.post("/master/feedback",data={**data,"csrf_token":b["csrf"]}).status_code,403)
        for _ in range(2):
            self.assertEqual(client.post("/master/feedback",data=data).status_code,200)
        feedback=self.db.rows("SELECT * FROM pilot_feedback")
        self.assertEqual(len(feedback),1)
        self.assertIn("Не получилась запись &lt;тест&gt;",client.get("/master/feedback").text)
        self.assertNotIn("Не получилась запись",other.get("/master/feedback").text)
        self.assertEqual(other.get("/master-admin/feedback").status_code,404)
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
            op=TestClient(create_app(self.db,False));op.auth=("admin","operator-pass")
            r=op.get("/master-admin/feedback")
            self.assertIn("Не получилась запись &lt;тест&gt;",r.text)
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',r.text)[1]
            self.assertEqual(op.post(f'/master-admin/feedback/{feedback[0]["id"]}',data={"csrf_token":csrf,"resolved":1}).status_code,200)
            self.assertIn("Решено",client.get("/master/feedback").text)

    def test_feedback_categories_with_last_column_wins(self):
        # psycopg dict_row uses the last value when SQL returns duplicate names.
        from app.pilot import FEEDBACK_TYPES
        client,account,_=self.master_client()
        for kind in FEEDBACK_TYPES:
            response=client.post("/master/feedback",data={
                "csrf_token":account["csrf"],"kind":kind,"body":"Текст "+kind})
            self.assertEqual(response.status_code,200)
        original=self.db.connect
        def connect():
            conn=original()
            if not self.db.pg:
                conn.row_factory=lambda cur,row:dict(zip((col[0] for col in cur.description),row))
            return conn
        with patch.object(self.db,"connect",connect), patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
            op=TestClient(create_app(self.db,False))
            op.auth=("admin","operator-pass")
            page=op.get("/master-admin/feedback")
            self.assertEqual(page.status_code,200)
            for kind,label in FEEDBACK_TYPES.items():
                self.assertIn(f"<h2>{label}</h2>",page.text)
                self.assertIn("Текст "+kind,page.text)

    def test_pilot_trial_is_explicit_idempotent_and_no_auto_shutdown(self):
        from app import access,onboarding as ob,pilot
        client,a,_=self.master_client()
        test,b,_=self.master_client("test")
        with self.assertRaises(ValueError):pilot.start_trial(self.db,a["draft_id"])
        tid=ob.connect(self.db,a["draft_id"],"333",999,"token")
        tb=ob.connect(self.db,b["draft_id"],"444",888,"token")
        with self.db.tx(True) as c:
            c.execute("UPDATE tenants SET enabled=1 WHERE id IN (?,?)",(tid,tb))
        receive(self.db,self.db.tenant(tid),[],"123")
        receive(self.db,self.db.tenant(tb),[],"123")
        with self.assertRaises(ValueError):pilot.start_trial(self.db,a["draft_id"])
        with self.db.tx(True) as c:c.execute("UPDATE master_accounts SET notification_checked=1 WHERE id IN (?,?)",(a["id"],b["id"]))
        with self.assertRaises(ValueError):pilot.start_trial(self.db,b["draft_id"])
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"operator-pass"}):
            op=TestClient(create_app(self.db,False));op.auth=("admin","operator-pass")
            url=f'/master-admin/{a["draft_id"]}/start-trial'
            r=op.get(f'/onboarding/{a["draft_id"]}')
            self.assertIn("Начать 30-дневный пилот",r.text)
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',r.text)[1]
            self.assertEqual(client.post(url,data={"csrf_token":a["csrf"],"confirmed":1}).status_code,404)
            self.assertEqual(op.post(url,data={"csrf_token":csrf}).status_code,400)
            self.assertEqual(op.post(url,data={"csrf_token":csrf,"confirmed":1}).status_code,200)
            overview=op.get("/master-admin/pilots")
            self.assertIn("Пилот до",overview.text)
            self.assertEqual(client.get("/master-admin/pilots").status_code,404)
        current=access.session(self.db,client.cookies[access.COOKIE])
        self.assertIsNotNone(current["trial_started"])
        pilot.start_trial(self.db,a["draft_id"],now=utcnow()+timedelta(days=1))
        self.assertEqual(access.session(self.db,client.cookies[access.COOKIE])["trial_started"],current["trial_started"])
        self.assertIn("Пилот до",client.get("/master").text)
        with self.db.tx(True) as c:c.execute("UPDATE master_accounts SET trial_started=? WHERE id=?",(stamp(utcnow()-timedelta(days=31)),a["id"]))
        self.assertIn("Пробный период завершён",client.get("/master").text)
        self.assertEqual(self.db.tenant(tid)["enabled"],1)
        self.assertEqual(client.get(f"/studio/{tid}").status_code,200)

    def test_pilot_results_scope_period_and_no_false_revenue(self):
        from app import onboarding as ob,pilot
        c,a,_=self.master_client()
        tid=ob.connect(self.db,a["draft_id"],"333",999,"token")
        with self.db.tx(True) as x:
            x.execute("UPDATE tenants SET enabled=1 WHERE id=?",(tid,))
            for peer in (1,1,2):self.db.record(x,tid,peer,"user","вопрос")
            self.db.record(x,tid,999,"owner_user","вопрос мастера")
            self.db.record(x,self.second,33,"user","чужая запись")
            x.execute("INSERT INTO history(tenant_id,peer,role,content,created) VALUES(?,?,?,?,?)",(tid,7,"user","прошлое",stamp(utcnow()-timedelta(days=40))))
            x.execute("INSERT INTO history(tenant_id,peer,role,content) VALUES(?,?,?,?)",(tid,7,"user","без даты"))
            for key,peer in (("reply:"+str(tid)+":1",1),("reply:"+str(tid)+":2",2),("owner:"+str(tid)+":3",999),("reply:"+str(tid)+":4",999)):
                self.db.enqueue(x,tid,peer,"ответ",dedup=key)
            x.execute("UPDATE outbox SET sent=1 WHERE dedup IN (?,?,?)",(f"reply:{tid}:1",f"owner:{tid}:3",f"reply:{tid}:4"))
        service=self.db.services(tid)[0]["id"]
        self.assertTrue(self.book(tid=tid,peer=1,sid=service)[1])
        self.assertTrue(self.book(tid=self.second,peer=22,sid=self.sid2)[1])
        vals=pilot.stats(self.db,tid,30)
        self.assertEqual((vals["messages"],vals["peers"],vals["delivered"],vals["appointments"],vals["amount"]),(3,2,1,1,1700))
        self.assertNotIn("2500",c.get("/master/results").text)
        r=c.get("/master/results?days=7")
        self.assertIn("1 700 ₽",r.text)
        self.assertIn("не полученная выручка",r.text)
        self.assertEqual(c.get("/master/results?days=300").status_code,400)
        self.assertNotIn("вопрос",r.text)

    def test_master_notification_preferences_and_queued_messages(self):
        from app import onboarding as ob
        client,a,_=self.master_client()
        tid=ob.connect(self.db,a["draft_id"],"333",999,"token")
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=1 WHERE id=?",(tid,))
        t=self.db.tenant(tid)
        self.assertTrue(self.book(tid=tid,peer=123,sid=self.db.services(tid)[0]["id"])[1])
        appt=self.db.rows("SELECT * FROM appointments WHERE tenant_id=?",(tid,))[0]
        with self.db.tx(True) as c:
            self.db.enqueue(c,tid,123,"reminder",dedup=f'remind:{tid}:{appt["id"]}')
            self.db.enqueue(c,tid,999,"daily",dedup=f'morning:{tid}:2026-12-29')
            self.db.enqueue(c,tid,123,"booking change",dedup="booking-change-test")
        data={"csrf_token":a["csrf"],"morning_hour":9,"morning_enabled":0,"reminders_enabled":0}
        self.assertEqual(client.post(f"/studio/{self.second}/notifications",data=data).status_code,404)
        self.assertEqual(client.post(f"/studio/{tid}/notifications",data={**data,"morning_hour":25}).status_code,400)
        self.assertEqual(client.post(f"/studio/{tid}/notifications",data=data).status_code,200)
        t=self.db.tenant(tid)
        self.assertEqual((t["morning_hour"],t["morning_enabled"],t["reminders_enabled"]),(9,0,0))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE tenant_id=? AND sent=2",(tid,))),2)
        self.assertEqual(self.db.rows("SELECT sent FROM outbox WHERE dedup='booking-change-test'")[0]["sent"],0)
        before=len(self.db.rows("SELECT * FROM outbox WHERE tenant_id=?",(tid,)))
        reminders(self.db,t,now=utcnow()+timedelta(days=1))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE tenant_id=?",(tid,))),before)
        self.assertEqual(self.db.tenant(self.second)["reminders_enabled"],1)
        self.assertEqual(client.post(f"/studio/{tid}/notifications",data={**data,"morning_enabled":1}).status_code,200)
        t=self.db.tenant(tid)
        day=utcnow().astimezone(ZoneInfo(t["timezone"])).replace(hour=8,minute=59,second=0,microsecond=0)+timedelta(days=3)
        reminders(self.db,t,now=day)
        key=f"morning:{tid}:{day.date()}"
        self.assertFalse(self.db.rows("SELECT * FROM outbox WHERE dedup=?",(key,)))
        reminders(self.db,t,now=day+timedelta(minutes=1))
        reminders(self.db,t,now=day+timedelta(hours=1))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE dedup=?",(key,))),1)

    def test_public_probe_requires_tls_service_marker_and_private_operator_paths(self):
        from app.public_probe import check
        from urllib.error import HTTPError
        from io import BytesIO
        host="example.test"
        class Response(BytesIO):
            def __init__(self,url,body):
                super().__init__(body.encode());self.url=url
            def geturl(self):return self.url
        def open_url(url,timeout=7):
            if url.endswith("/health"):
                return Response(url,'{"status":"ok","db":true,"service":"my-admin-public"}')
            if url.endswith(("/master-admin/invites","/onboarding/new","/studio")):
                raise HTTPError(url,404,"not found",None,None)
            if url.endswith("/master/login"):
                return Response(url,'<form action="/master/login"><input type="password"></form>')
            return Response(url.replace("http://","https://"),'Мой администратор <button id="quick">')
        self.assertTrue(check(host,open_url))
        for missing in ["/","/master/login"]:
            def old(url,timeout=7):
                if url=="https://"+host+missing:return Response(url,"Мой администратор")
                return open_url(url)
            with self.assertRaises(ValueError):check(host,old)
        def incorrect(url,timeout=7):
            if url.endswith("/health"):return Response(url,'{"status":"ok","db":true,"service":"my-admin-operator"}')
            return open_url(url)
        with self.assertRaises(ValueError):check(host,incorrect)
        def exposed(url,timeout=7):
            if url.endswith("/master-admin/invites"):return Response(url,"Admin")
            return open_url(url)
        with self.assertRaises(ValueError):check(host,exposed)
        def insecure(url,timeout=7):
            if url.startswith("http://"):return Response(url,"Мой администратор")
            return open_url(url)
        with self.assertRaises(ValueError):check(host,insecure)

    def test_onboarding_two_studios(self):
        from app.onboarding import Profile,save,connect
        def profile(name,price):
            return Profile(name=name,timezone="Asia/Krasnoyarsk",services=[{"name":"Маникюр","price":price,"minutes":60}],
                           hours={str(i):[["09:00","20:00"]] for i in range(7)},address="Адрес "+name,notes="По записи")
        a=save(self.db,profile("Тестовая",1200),"test")
        b=save(self.db,profile("Мастер",2100),"pilot")
        self.assertEqual(len(self.db.rows("SELECT * FROM tenants")),2)
        ta=connect(self.db,a,"https://vk.ru/club333",999,"test-key")
        self.assertEqual(connect(self.db,a,"333",999,"ignored"),ta)
        with self.assertRaises(ValueError):connect(self.db,b,"333",999,"")
        self.assertIsNone(self.db.rows("SELECT tenant_id FROM onboarding WHERE id=?",(b,))[0]["tenant_id"])
        tb=connect(self.db,b,"444",888,"")
        self.assertNotEqual(ta,tb)
        self.assertEqual(self.db.tenant(ta)["enabled"],0)
        self.assertEqual(self.db.tenant(tb)["enabled"],0)
        self.assertEqual(self.db.tenant(ta)["token"],"test-key")
        self.assertEqual(self.db.tenant(tb)["owner_id"],888)
        self.assertIn("Адрес Мастер",self.db.tenant(tb)["faq"])
        sa,sb=self.db.services(ta)[0],self.db.services(tb)[0]
        self.assertEqual((sa["price"],sb["price"]),(1200,2100))
        self.assertFalse(self.book(ta,1,sa["id"])[1])
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=1 WHERE id IN (?,?)",(ta,tb))
        self.assertTrue(self.book(ta,1,sa["id"])[1])
        self.assertTrue(self.book(tb,1,sb["id"])[1])
        with self.assertRaises(ValueError):save(self.db,profile("Изменение",1),"test",a)
        with self.assertRaises(ValueError):connect(self.db,a,"555",999,"")
        self.assertEqual(len(self.db.rows("SELECT * FROM tenants")),4)

    def test_web_questionnaire(self):
        profile={"name":"Анна","timezone":"Asia/Krasnoyarsk","services":[{"name":"Своя услуга","price":1700,"minutes":90}],
                 "hours":{"0":[["09:00","12:00"],["14:00","18:00"]]},"notes":"Оплата наличными"}
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"password"}):
            client=TestClient(create_app(self.db,start_workers=False))
            client.auth=("admin","password")
            home=client.get("/")
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',home.text)[1]
            self.assertIn("Тестовая анкета",home.text)
            self.assertEqual(client.get("/onboarding/new?kind=test").status_code,200)
            html=client.get("/onboarding/form")
            self.assertIn("attachment",html.headers["Content-Disposition"])
            self.assertNotIn("csrf_token",html.text)
            self.assertIn("Скачать заполненную анкету",html.text)
            bad=client.post("/onboarding",data={"csrf_token":csrf,"kind":"test","profile_json":"{}"})
            self.assertEqual(bad.status_code,400)
            self.assertEqual(self.db.rows("SELECT * FROM onboarding"),[])
            r=client.post("/onboarding/import",data={"csrf_token":csrf},files={"file":("profile.json",json.dumps(profile),"application/json")},follow_redirects=False)
            self.assertEqual(r.status_code,303)
            url=r.headers["location"]
            self.assertIn("1700",client.get(url).text)
            self.assertIn("Своя услуга",client.get(url+"/edit").text)
            profile["services"][0]["price"]=1800
            r=client.post(url+"/edit",data={"csrf_token":csrf,"profile_json":json.dumps(profile)},follow_redirects=False)
            self.assertEqual(r.status_code,303)
            self.assertEqual(client.post(url+"/connect",data={"csrf_token":csrf,"group_id":"111","owner_id":999}).status_code,400)
            r=client.post(url+"/connect",data={"csrf_token":csrf,"group_id":"333","owner_id":999},follow_redirects=False)
            self.assertEqual(r.status_code,303)
            t=self.db.rows("SELECT * FROM tenants WHERE group_id=333")[0]
            self.assertEqual(json.loads(t["hours"]),profile["hours"])
            self.assertEqual(self.db.services(t["id"])[0]["price"],1800)
            self.assertEqual(t["enabled"],0)
            self.assertIn("Бот отключён",client.get(r.headers["location"].split("#")[0]).text)
            self.assertEqual(client.get("/onboarding/9999").status_code,404)

    def test_race_20(self):
        plans=[self.plan(self.tid,i+1,self.sid) for i in range(20)]
        with ThreadPoolExecutor(max_workers=20) as ex:
            results=list(ex.map(lambda i:self.confirm(self.tid,i+1,plans[i]),range(20)))
        self.assertEqual(sum(ok for _,ok in results),1)
        self.assertEqual(len(self.active()),1)
    def test_tenant_isolation(self):
        self.assertTrue(self.book()[1])
        self.assertTrue(self.book(self.second,1,self.sid2)[1])
        self.assertEqual(self.active(self.second)[0]["service_name"],"Ресницы")
        with self.assertRaises(ValueError):self.db.available(self.tid,self.sid2,self.day)
    def test_overlap_and_adjacent(self):
        self.assertTrue(self.book()[1])
        self.assertFalse(self.confirm(self.tid,2,self.plan(self.tid,2,self.sid,self.day+"T11:00+07:00"))[1])
        self.assertTrue(self.confirm(self.tid,3,self.plan(self.tid,3,self.sid,self.day+"T11:30+07:00"))[1])
    def test_no_commit_without_confirmation(self):
        self.plan(self.tid,1,self.sid);self.assertEqual(self.active(),[])
    def test_confirmation_bound_to_peer(self):
        nonce=self.plan(self.tid,1,self.sid)
        self.assertFalse(self.confirm(self.tid,2,nonce)[1])
        self.assertTrue(self.confirm(self.tid,1,nonce)[1])
        self.assertFalse(self.confirm(self.tid,1,nonce)[1])
    def test_expired(self):
        nonce=self.plan(self.tid,1,self.sid)
        with self.db.tx(True) as c:c.execute("UPDATE pending SET expires='2000-01-01' WHERE peer=1")
        self.assertFalse(self.confirm(self.tid,1,nonce)[1])
    def test_price_change_requires_new_confirmation(self):
        nonce=self.plan(self.tid,1,self.sid)
        self.db.service(self.tid,"Маникюр",2000,90)
        self.assertFalse(self.confirm(self.tid,1,nonce)[1])
    def test_no_book_outside_hours(self):
        self.assertFalse(self.confirm(self.tid,1,self.plan(self.tid,1,self.sid,self.day+"T19:30+07:00"))[1])
    def test_no_past_booking(self):
        self.assertFalse(self.confirm(self.tid,1,self.plan(self.tid,1,self.sid,"2000-01-01T10:00+07:00"))[1])
    def test_conflicted_move_preserves_old(self):
        self.book();old=self.active()[0]
        self.confirm(self.tid,2,self.plan(self.tid,2,self.sid,self.day+"T12:00+07:00"))
        with self.db.tx(True) as c:n=self.db.propose(c,self.tid,1,{"kind":"move","booking_id":old["id"],"service_id":self.sid,"start":self.day+"T12:00+07:00","price":1800,"minutes":90})
        self.assertFalse(self.confirm(self.tid,1,n)[1]);self.assertEqual(len(self.active()),2)
    def test_cancel_foreign(self):
        self.book();old=self.active()[0]
        with self.db.tx(True) as c:n=self.db.propose(c,self.tid,2,{"kind":"cancel","booking_id":old["id"]})
        self.assertFalse(self.confirm(self.tid,2,n)[1]);self.assertEqual(len(self.active()),1)
    def test_agent_flow_and_replay(self):
        model=Mock(side_effect=[Decision(kind="slots",service_id=self.sid,day=self.day),Decision(kind="book",service_id=self.sid,start=self.start)])
        a=Agent(self.db,model)
        a.process(self.tid,1,"Есть завтра?","1")
        a.process(self.tid,1,"В 10","2")
        self.assertFalse(self.active())
        p=self.db.rows("SELECT nonce FROM pending")[0]["nonce"]
        a.process(self.tid,1,"Подтвердить","3",{"confirm":p})
        a.process(self.tid,1,"Подтвердить","3",{"confirm":p})
        self.assertEqual(len(self.active()),1)
        self.assertEqual(model.call_count,2)
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE dedup='reply:1:3'")),1)
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE peer=999")),1)
    def test_real_slots_and_suggest_alternatives(self):
        self.book(peer=1)
        model=Mock(side_effect=[Decision(kind="slots",service_id=self.sid,day=self.day),
                                 Decision(kind="book",service_id=self.sid,start=self.start)])
        a=Agent(self.db,model)
        a.process(self.tid,2,"Есть время?","slots")
        a.process(self.tid,2,"В 10","occupied")
        replies=self.db.rows("SELECT body FROM outbox WHERE peer=2 ORDER BY id")
        self.assertIn("1800",replies[0]["body"])
        self.assertNotIn("10:00",replies[0]["body"])
        self.assertIn("11:30",replies[0]["body"])
        self.assertIn("Ближайшие свободные варианты",replies[1]["body"])
        self.assertFalse(self.db.rows("SELECT * FROM pending WHERE peer=2"))

    def test_no_availability_on_closed_day(self):
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET hours=? WHERE id=?",("{}",self.tid))
        a=Agent(self.db,Mock(return_value=Decision(kind="slots",service_id=self.sid,day=self.day)))
        a.process(self.tid,2,"Есть время?","closed")
        text=self.db.rows("SELECT body FROM outbox WHERE peer=2")[0]["body"]
        self.assertIn("свободного времени",text)
        self.assertIn("нет",text)

    def test_reminders_not_immediately_after_booking(self):
        from app.store import parse_dt
        self.assertTrue(self.book(peer=1)[1])
        row=self.active()[0];start=parse_dt(row["start"])
        t=self.db.tenant(self.tid)
        with self.db.tx(True) as c:c.execute("UPDATE appointments SET created=? WHERE id=?",(stamp(start-timedelta(hours=23)),row["id"]))
        reminders(self.db,t,now=start-timedelta(hours=23))
        self.assertFalse(self.db.rows("SELECT * FROM outbox WHERE dedup LIKE ?",("remind:%",)))
        reminders(self.db,t,now=start-timedelta(hours=2))
        reminders(self.db,t,now=start-timedelta(hours=1))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE dedup LIKE ?",("remind:%",))),1)
        # Booking less than 2h before the appointment: no reminder immediately after confirmation.
        with self.db.tx(True) as c:
            c.execute("DELETE FROM outbox WHERE dedup LIKE ?",("remind:%",))
            c.execute("UPDATE appointments SET created=? WHERE id=?",(stamp(start-timedelta(hours=1)),row["id"]))
        reminders(self.db,t,now=start-timedelta(minutes=59))
        self.assertFalse(self.db.rows("SELECT * FROM outbox WHERE dedup LIKE ?",("remind:%",)))
        # Early booking keeps the 24-hour reminder.
        with self.db.tx(True) as c:c.execute("UPDATE appointments SET created=? WHERE id=?",(stamp(start-timedelta(days=2)),row["id"]))
        reminders(self.db,t,now=start-timedelta(hours=24))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE dedup LIKE ?",("remind:%",))),1)

    def test_demo_role_switch_persists_without_model_or_second_account(self):
        tid=self.db.create(244643963,"Demo",owner_id=999,hours=self.hours)
        model=Mock(return_value=Decision(kind="answer",answer="Готово"))
        a=Agent(self.db,model)
        a.process(tid,999,"/мастер","switch",from_owner=True)
        self.assertEqual(model.call_count,0)
        Agent(self.db,model).process(tid,999,"Какое расписание?","master",from_owner=True)
        self.assertTrue(model.call_args.args[1]["verified_owner"])
        a.process(tid,999,"/клиент","back",from_owner=True)
        a.process(tid,999,"Сколько стоит?","client",from_owner=True)
        self.assertFalse(model.call_args.args[1]["verified_owner"])
        a.process(tid,444,"/мастер","other",from_owner=True)
        self.assertFalse(model.call_args.args[1]["verified_owner"])
        self.assertEqual(len(self.db.rows("SELECT * FROM demo_modes")),1)

    def test_move_existing_booking_with_local_context_without_service_id(self):
        self.assertTrue(self.book(peer=1)[1])
        new_start=self.day+"T14:00+07:00"
        model=Mock(return_value=Decision(kind="move",start=new_start))
        a=Agent(self.db,model)
        a.process(self.tid,1,"Перенесите на 14:00","move")
        ctx=model.call_args.args[1]
        self.assertIn("T10:00:00+07:00",ctx["my_bookings"][0]["start"])
        self.assertTrue(self.active())
        row=self.db.rows("SELECT nonce FROM pending WHERE peer=1")[0]
        a.process(self.tid,1,"Подтвердить","confirm",{"confirm":row["nonce"]})
        active=self.active()
        self.assertEqual(len(active),1)
        from app.store import parse_dt
        self.assertEqual(parse_dt(active[0]["start"]).astimezone(ZoneInfo("Asia/Krasnoyarsk")).hour,14)
        self.assertEqual(active[0]["service_name"],"Маникюр")

    def test_handoff_does_not_silence_next_question(self):
        a=Agent(self.db,Mock(side_effect=[Decision(kind="handoff"),Decision(kind="answer",answer="1800 ₽")]))
        a.process(self.tid,1,"Неизвестный вопрос","handoff")
        self.assertTrue(self.db.rows("SELECT * FROM attention"))
        self.assertFalse(self.db.rows("SELECT * FROM handoff"))
        a.process(self.tid,1,"Сколько стоит?","next")
        self.assertIn("1800",self.db.rows("SELECT body FROM outbox WHERE peer=1 ORDER BY id DESC")[0]["body"])

    def test_batch_atomic_and_conflict(self):
        self.db.service(self.tid,"Педикюр",2200,90)
        sid2=next(s["id"] for s in self.db.services(self.tid) if s["name"]=="Педикюр")
        def decision(second):
            return Decision(kind="book_many",bookings=[{"service_id":self.sid,"start":self.start},
                          {"service_id":sid2,"start":self.day+"T"+second+"+07:00"}])
        a=Agent(self.db,Mock(side_effect=[decision("11:00"),decision("12:00"),decision("12:00")]))
        a.process(self.tid,1,"Две услуги","overlap")
        self.assertFalse(self.db.rows("SELECT * FROM pending"))
        self.assertFalse(self.active())
        a.process(self.tid,1,"Две услуги без пересечения","ok")
        nonce=self.db.rows("SELECT nonce FROM pending WHERE peer=1")[0]["nonce"]
        # A second client books only the later slot while the first is deciding.
        self.assertTrue(self.confirm(self.tid,2,self.plan(self.tid,2,sid2,self.day+"T12:00+07:00"))[1])
        a.process(self.tid,1,"Подтвердить","race",{"confirm":nonce})
        self.assertEqual(len(self.active()),1)
        self.assertEqual(self.active()[0]["peer"],2)
        with self.db.tx(True) as c:c.execute("UPDATE appointments SET active=0")
        a.process(self.tid,1,"Две услуги","again")
        nonce=self.db.rows("SELECT nonce FROM pending WHERE peer=1")[0]["nonce"]
        a.process(self.tid,1,"Подтвердить","done",{"confirm":nonce})
        self.assertEqual(len(self.active()),2)
        self.assertTrue(all(r["peer"]==1 for r in self.active()))

    def test_acceptance_harness_records_failures_without_live_api(self):
        from app.acceptance import run_suite
        from contextlib import redirect_stdout
        import io
        with redirect_stdout(io.StringIO()):
            report=run_suite(self.db,lambda db:Mock(return_value=Decision(kind="answer",answer="Некорректный ответ")))
        self.assertEqual(report["total"],9)
        self.assertLess(report["passed"],report["total"])
        self.assertTrue(all(r["checks"] for r in report["scenarios"]))
        self.assertFalse(next(r for r in report["scenarios"] if r["scenario"]=="Перенос")["passed"])

    def test_deploy_failure_report_keeps_error_and_removes_keys(self):
        from app.reporter import deployment_report
        report=deployment_report(1,"ERROR: SQL failed\nkey=example-secret",{"LLM_API_KEY":"example-secret","MY_ADMIN_RELEASE_SHA":"test"})
        self.assertEqual(report["result"],"FAIL")
        self.assertEqual(report["release"],"test")
        self.assertIn("SQL failed",report["log"])
        self.assertNotIn("example-secret",report["log"])

    def test_postgres_placeholder_translation_preserves_percent(self):
        from app.store import PGConnection
        c=PGConnection.__new__(PGConnection);c.conn=Mock()
        c.execute("SELECT '100%'")
        c.conn.execute.assert_called_once_with("SELECT '100%'")
        c.conn.reset_mock()
        c.execute("SELECT ? WHERE 'abc' LIKE 'a%'",("value",))
        c.conn.execute.assert_called_once_with("SELECT %s WHERE 'abc' LIKE 'a%%'",("value",))
        # Verify both adapters against the real database when configured.
        self.assertEqual(self.db.rows("SELECT '100%' AS value")[0]["value"],"100%")
        self.assertEqual(self.db.rows("SELECT ? AS value WHERE 'abc' LIKE 'a%'",("ok",))[0]["value"],"ok")

    def test_relative_dates_resolved_from_studio_clock_not_booking_date(self):
        from app.agent import resolve_dates
        from datetime import datetime
        now=datetime(2026,12,29,15,0,tzinfo=ZoneInfo("Asia/Krasnoyarsk"))
        own=[{"id":1,"start":"2026-12-30T16:00:00+07:00"}]
        wrong=Decision(kind="move",booking_id=1,start="2026-12-31T14:00:00+07:00",date_ref="tomorrow")
        resolved=resolve_dates(wrong,now,own)
        self.assertEqual(resolved.start,"2026-12-30T14:00:00+07:00")
        keep=resolve_dates(wrong.model_copy(update={"date_ref":"booking_day"}),now,own)
        self.assertEqual(keep.start,"2026-12-30T14:00:00+07:00")
        blocked=resolve_dates(Decision(kind="block",date_ref="tomorrow",start="2027-01-01T22:00+07:00",end="2027-01-02T01:00+07:00"),now,[])
        self.assertEqual(blocked.start,"2026-12-30T22:00:00+07:00")
        self.assertEqual(blocked.end,"2026-12-31T01:00:00+07:00")
        next_year=resolve_dates(Decision(kind="slots",date_ref="day_after_tomorrow"),now+timedelta(days=1),[])
        self.assertEqual(next_year.day,"2027-01-01")

    def test_owner_schedule_context_uses_tenant_bookings(self):
        self.assertTrue(self.book(peer=1)[1])
        self.assertTrue(self.book(self.second,1,self.sid2)[1])
        model=Mock(return_value=Decision(kind="schedule"))
        a=Agent(self.db,model)
        a.process(self.tid,999,"Какие записи у меня?","schedule",from_owner=True)
        ctx=model.call_args.args[1]
        self.assertTrue(ctx["verified_owner"])
        self.assertEqual(ctx["my_bookings"],[])
        self.assertEqual(len(ctx["studio_schedule"]),1)
        self.assertEqual(ctx["studio_schedule"][0]["service_name"],"Маникюр")
        self.assertIn("T10:00:00+07:00",ctx["studio_schedule"][0]["start"])
        self.assertIn("10:00",self.db.rows("SELECT body FROM outbox WHERE peer=999")[0]["body"])
        a.process(self.tid,1,"Чужие записи?","client")
        self.assertNotIn("studio_schedule",model.call_args.args[1])
        self.assertNotIn("Ресницы",json.dumps(ctx,ensure_ascii=False))

    def test_numeric_time_guard_prevents_unrelated_time(self):
        from app.agent import numeric_clock_matches
        from datetime import datetime
        tz=ZoneInfo("Asia/Krasnoyarsk")
        proposed=datetime.fromisoformat(self.day+"T09:00+07:00")
        self.assertFalse(numeric_clock_matches("давайте на 3",proposed,tz))
        self.assertFalse(numeric_clock_matches("в 13:15",proposed,tz))
        self.assertTrue(numeric_clock_matches("в 9",proposed,tz))
        a=Agent(self.db,Mock(return_value=Decision(kind="book",service_id=self.sid,start=self.day+"T09:00+07:00")))
        a.process(self.tid,1,"Давайте на 3","bad-time")
        self.assertFalse(self.db.rows("SELECT * FROM pending"))
        self.assertIn("Уточните",self.db.rows("SELECT body FROM outbox WHERE peer=1")[0]["body"])

    def test_openings_take_duration_breaks_and_other_tenants_into_account(self):
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"secret"}):
            client=TestClient(create_app(self.db,False))
            auth=("admin","secret")
            url=f"/studio/{self.tid}/openings?day={self.day}"
            self.assertTrue(self.book()[1])
            with self.db.tx(True) as c:
                h={str(d):[["09:00","12:00"],["13:00","15:00"]] for d in range(7)}
                c.execute("UPDATE tenants SET hours=? WHERE id=?",(json.dumps(h),self.tid))
            r=client.get(url,auth=auth)
            self.assertEqual(r.status_code,200)
            draft=r.text.split('id="draft">')[1].split('</textarea>')[0]
            self.assertIn('13:00 · 13:30',draft)
            for t in ("09:00","10:00","11:30","12:00","14:00","Ресницы"):
                self.assertNotIn(t,draft)
            self.assertIn("sel=-111",draft)
            self.assertEqual(client.get(url+f"&service_id={self.sid2}",auth=auth).status_code,404)
            with self.db.tx(True) as c:c.execute("UPDATE tenants SET hours=? WHERE id=?",("{}",self.tid))
            self.assertIn("Нет свободного времени",client.get(url,auth=auth).text)
            self.assertEqual(len(self.active()),1)

    def test_stale_hours_do_not_overwrite_or_cancel(self):
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"secret"}):
            client=TestClient(create_app(self.db,False))
            auth=("admin","secret")
            self.assertTrue(self.book()[1])
            url=f"/studio/{self.tid}"
            view=client.get(url,auth=auth).text
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',view).group(1)
            data=dict(csrf_token=csrf,previous=self.db.tenant(self.tid)["hours"],hours_json="{}")
            self.assertEqual(client.post(url+"/hours",data=data,auth=auth,follow_redirects=False).status_code,303)
            data["hours_json"]=json.dumps(self.hours)
            self.assertEqual(client.post(url+"/hours",data=data,auth=auth).status_code,409)
            self.assertEqual(self.db.tenant(self.tid)["hours"],"{}")
            self.assertEqual(len(self.active()),1)
            result=client.get(url+"?week="+self.day,auth=auth).text
            for label in ("Вне рабочего графика","Вся неделя","Обед во все рабочие дни","Отменить правки"):
                self.assertIn(label,result)

    def test_hours_intervals_and_web_editing(self):
        import re
        os.environ["ADMIN_PASSWORD"]="test-secret"
        client=TestClient(create_app(self.db,False))
        auth=("admin","test-secret")
        page=client.get(f"/studio/{self.tid}?week={self.day}",auth=auth)
        self.assertEqual(page.status_code,200)
        self.assertIn("Календарь записей",page.text)
        self.assertIn("База знаний",page.text)
        self.assertEqual(page.text.count('class="hour-cell"'),336)
        csrf=re.search(r'name="csrf_token" value="([^"]+)"',page.text).group(1)
        h={str(i):[["09:00","12:00"],["14:00","19:00"]] for i in range(7)}
        self.assertEqual(client.post(f"/studio/{self.tid}/hours",auth=auth,data={"hours_json":json.dumps(h),"csrf_token":csrf},follow_redirects=False).status_code,303)
        slots=self.db.available(self.tid,self.sid,self.day)
        self.assertIn(self.day+"T10:30+07:00",slots)
        self.assertNotIn(self.day+"T11:00+07:00",slots)
        self.assertNotIn(self.day+"T12:00+07:00",slots)
        self.assertIn(self.day+"T14:00+07:00",slots)
        self.assertFalse(self.confirm(self.tid,1,self.plan(self.tid,1,self.sid,self.day+"T11:30+07:00"))[1])
        self.assertTrue(self.book(peer=1)[1])
        data={"name":"Маникюр обновлённый","price":"2100","minutes":"60","active":"1","csrf_token":csrf}
        self.assertEqual(client.post(f"/studio/{self.tid}/service/{self.sid}",auth=auth,data=data,follow_redirects=False).status_code,303)
        self.assertEqual(self.db.services(self.tid)[0]["price"],2100)
        self.assertEqual(self.active()[0]["price"],1800)
        self.assertEqual(self.active()[0]["service_name"],"Маникюр")
        self.assertEqual(client.post(f"/studio/{self.tid}/service/{self.sid2}",auth=auth,data=data,follow_redirects=False).status_code,404)
        data.pop("active")
        self.assertEqual(client.post(f"/studio/{self.tid}/service/{self.sid}",auth=auth,data=data,follow_redirects=False).status_code,303)
        self.assertFalse(self.db.services(self.tid))
        self.assertTrue(self.active())
        self.assertIn("Маникюр",client.get(f"/studio/{self.tid}?week={self.day}",auth=auth).text)
        client.post(f"/studio/{self.tid}/faq",auth=auth,data={"faq":"Новая информация","csrf_token":csrf})
        client.post(f"/studio/{self.tid}/vk-settings",auth=auth,data={"enabled":1,"owner_id":999,"csrf_token":csrf})
        self.assertEqual(self.db.tenant(self.tid)["faq"],"Новая информация")

    def test_provider_failure(self):
        a=Agent(self.db,Mock(side_effect=TimeoutError()))
        a.process(self.tid,1,"Привет","1")
        self.assertIn("недоступен",self.db.rows("SELECT body FROM outbox WHERE peer=1")[0]["body"])
        self.assertFalse(self.active())
    def test_invalid_owner_action_denied(self):
        a=Agent(self.db,Mock(return_value=Decision(kind="price",service_id=self.sid,price=1)))
        a.process(self.tid,1,"измени цену","1",from_owner=True)
        self.assertFalse(self.db.rows("SELECT * FROM pending"))
        self.assertEqual(self.db.services(self.tid)[0]["price"],1800)
    def test_owner_block(self):
        a=Agent(self.db,Mock(return_value=Decision(kind="block",start=self.start,end=self.day+"T14:00+07:00")))
        a.process(self.tid,999,"Закрой время","1",from_owner=True)
        p=self.db.rows("SELECT nonce FROM pending")[0]["nonce"]
        a.process(self.tid,999,"Подтвердить","2",{"confirm":p},True)
        self.assertTrue(self.db.rows("SELECT * FROM blocks"))
        self.assertNotIn(self.start,self.db.available(self.tid,self.sid,self.day))
    def test_operator_during_llm_and_immediate_resume(self):
        t=self.db.tenant(self.tid)
        event={"type":"message_new","event_id":"u","object":{"message":{"from_id":1,"peer_id":1,"text":"Цена"}}}
        manual={"type":"message_reply","event_id":"m","object":{"peer_id":1,"random_id":888,"text":"Я отвечу"}}
        receive(self.db,t,[event],"1")
        def answer(*args):
            receive(self.db,t,[manual,manual],"2")
            with self.db.tx(True) as c:c.execute("DELETE FROM handoff WHERE tenant_id=?",(self.tid,))
            return Decision(kind="answer",answer="Лишний ответ")
        drain_inbox(self.db,Agent(self.db,Mock(side_effect=answer)),t)
        self.assertFalse(self.db.rows("SELECT * FROM outbox"))
        self.assertEqual([r["role"] for r in self.db.rows("SELECT role FROM history ORDER BY id")],["user","manual"])
    def test_operator_timeout_and_echo(self):
        t=self.db.tenant(self.tid)
        a=Agent(self.db,Mock(return_value=Decision(kind="answer",answer="Ответ")))
        a.process(self.tid,1,"цена","first")
        row=self.db.rows("SELECT * FROM outbox")[0]
        def outgoing(key,rid):
            return {"type":"message_reply","event_id":key,"object":{"peer_id":1,"random_id":rid,"text":"Ответ"}}
        receive(self.db,t,[outgoing("echo",row["random_id"])],"1")
        self.assertFalse(self.db.rows("SELECT * FROM handoff"))
        nonce=self.plan(self.tid,1,self.sid)
        receive(self.db,t,[outgoing("master",0)],"2")
        self.assertEqual(self.db.rows("SELECT sent FROM outbox")[0]["sent"],2)
        a.process(self.tid,1,"да","next",{"confirm":nonce})
        self.assertFalse(self.active())
        self.assertFalse(self.db.rows("SELECT * FROM pending"))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),1)
        a.process(self.tid,2,"цена","other")
        a.process(self.second,1,"цена","another")
        self.assertEqual(a.model.call_count,3)
        with self.db.tx(True) as c:c.execute("UPDATE handoff SET until_at=?",(stamp(utcnow()-timedelta(seconds=1)),))
        a.process(self.tid,1,"цена","back")
        self.assertEqual(a.model.call_count,4)
        self.assertEqual(sum(m["role"]=="assistant" for m in a.model.call_args.args[1]["history"]),1)
    def test_control_day_and_pause(self):
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"secret"}):
            client=TestClient(create_app(self.db,False));client.auth=("admin","secret")
            base=f"/studio/{self.tid}"
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',client.get(base).text)[1]
            def post(path,**kw):return client.post(base+path,data=dict(kw,csrf_token=csrf))
            self.book()
            with self.db.tx(True) as c:self.db.record(c,self.tid,1,"user","Цена")
            self.assertIn("Вернуть помощника",post("/pause",minutes=0,peer=1).text)
            self.assertEqual(post("/pause",minutes=30,peer=99).status_code,404)
            receive(self.db,self.db.tenant(self.tid),[{"type":"message_reply","event_id":"x","object":{"peer_id":1,"text":"вижу"}}],"8")
            self.assertIsNone(self.db.rows("SELECT until_at FROM handoff")[0]["until_at"])
            post("/resume",peer=1)
            self.assertFalse(self.db.rows("SELECT * FROM handoff"))
            self.assertIn("Открыть день снова",post("/day",day=self.day,mode="close").text)
            self.assertFalse(self.db.available(self.tid,self.sid,self.day))
            self.assertEqual(len(self.active()),1)
            self.assertIn("Закрыто",client.get(base+"?week="+self.day).text)
            post("/day",day=self.day,mode="open")
            self.assertTrue(self.db.available(self.tid,self.sid,self.day))
            self.assertEqual(len(self.active()),1)
            self.assertIn("Перенос записей",client.get(base+"/import").text)
    def test_movein_combined_datetime_and_conflicting_services(self):
        from app.transfer import mapped,batch
        from datetime import date
        lines=[["Начало","Услуга","Имя"],[self.day+"T12:00:00","Маникюр","Лена"]]
        text=mapped(lines,"visits",[0,0,2,1,-1],True)
        rows,_=batch(self.db,self.tid,text)
        self.assertEqual(rows[0][0].date(),date.fromisoformat(self.day))
        self.assertEqual(rows[0][0].hour,12)
        with self.assertRaises(ValueError):mapped(lines,"visits",[0,0,1,1,-1],True)
        with self.assertRaises(ValueError):batch(self.db,self.tid,"Маникюр;2;30",kind="services")
        self.assertEqual(self.db.services(self.tid)[0]["price"],1800)

    def test_movein_xlsx_column_mapping_and_real_preview(self):
        from app.transfer import read_file
        from io import BytesIO
        from openpyxl import load_workbook
        import html
        client=self.desk()
        base=self.path+"/import"
        f=client.get(base+"/template?kind=people")
        wb=load_workbook(BytesIO(f.content))
        self.assertEqual(wb.active["B1"].value,"Телефон")
        ws=wb.create_sheet("База")
        ws.append(["Номер телефона","Имя","Лишнее"])
        ws.append(["8 (923) 123-45-67","Анна","<tag>"])
        buf=BytesIO();wb.save(buf)
        common={"csrf_token":self.csrf,"kind":"people"}
        def send(**params):return client.post(base,data=dict(common,**params)).text
        r=client.post(base+"/upload",data=dict(common,sheet="База"),files={"file":("a.xlsx",buf.getvalue())})
        self.assertIn("Сопоставьте столбцы",r.text)
        self.assertNotIn("<tag>",r.text)
        source=html.unescape(re.search('name="source" value="([^"]+)"',r.text)[1])
        preview=send(source=source,cols=["1","0","-1"],header="1")
        self.assertIn("Подтвердить перенос",preview)
        self.assertFalse(self.db.rows("SELECT * FROM contacts"))
        token=re.search('name="expected" value="([^"]+)"',preview)[1]
        text=html.unescape(re.search('<textarea hidden name="text" id="approved-rows">(.*?)</textarea>',preview,re.S)[1])
        self.assertIn("Добавлено — 1",send(text=text,expected=token))
        self.assertIn("Ничего не добавлено",send(text=text,expected=token))
        self.assertIn("Анна",client.get(self.path+"/clients",params={"q":"+79231234567"}).text)
        self.assertNotIn("Анна",client.get(f"/studio/{self.second}/clients").text)
        self.assertEqual(client.post(base+"/upload",data=dict(common,csrf_token="bad"),files={"file":("a.csv",b"1")}).status_code,403)
        self.assertEqual(read_file("a.csv","Имя;Телефон\nТаня;123".encode("cp1251"))[1][0],"Таня")
        ws["C3"]="=1+1";buf=BytesIO();wb.save(buf)
        with self.assertRaises(ValueError):read_file("a.xlsx",buf.getvalue(),"База")

    def test_movein_linking_and_safe_undo(self):
        from app import transfer,manual,portable
        from datetime import date
        def apply(k,text):
            _,token=transfer.batch(self.db,self.tid,text,kind=k)
            transfer.batch(self.db,self.tid,text,token,k)
            return self.db.rows("SELECT max(id) i FROM imports")[0]["i"]
        service=apply("services","Укладка;1 250 ₽;60\nМаникюр;1800;90")
        contact=apply("people","Аня;89231234567;Комната 3\nАня;+79231234567;")
        with self.assertRaises(ValueError):apply("people","Саша;89231234567")
        d=date.fromisoformat(self.day).strftime("%d.%m.%Y")
        visits=apply("visits",f"{d};10:00;Аня;Укладка;+7 923 123 45 67\n{d};12:00;Аня;Маникюр;89231234567")
        people=lambda: self.db.rows("SELECT * FROM contacts")
        self.assertEqual(len(people()),1)
        self.assertEqual({portable.client_ref(r) for r in self.active()},{people()[0]["ref"]})
        with self.assertRaises(ValueError):transfer.undo(self.db,self.second,visits)
        with self.assertRaises(ValueError):transfer.undo(self.db,self.tid,contact)
        transfer.undo(self.db,self.tid,visits)
        self.assertFalse(self.active())
        self.assertEqual(len(people()),1)
        transfer.undo(self.db,self.tid,contact)
        transfer.undo(self.db,self.tid,service)
        self.assertFalse(people())
        self.assertEqual(len(self.db.services(self.tid)),1)
        self.assertFalse(self.db.rows("SELECT * FROM outbox"))
        visits=apply("visits",f"{d};10:00;Аня;Маникюр;89231234567\n{d};12:00;Аня;Маникюр;89231234567")
        from app import pilot
        self.assertEqual(pilot.stats(self.db,self.tid)["appointments"],0)
        prev=min(self.active(),key=lambda r:r["id"])
        manual.change(self.db,self.tid,prev["id"],self.day+"T15:00")
        with self.assertRaises(ValueError):transfer.undo(self.db,self.tid,visits)
        self.assertEqual(len(self.active()),2)
        self.assertEqual(len({portable.client_ref(r) for r in self.active()}),1)

    def test_movein_review_prices_private(self):
        client=self.desk()
        url=f"/master-admin/review/{self.tid}?peer=1&day={self.day}"
        with self.db.tx(True) as c:
            self.db.record(c,self.second,1,"user","НЕ ПОКАЗЫВАТЬ")
            self.db.record(c,self.tid,1,"user","<script>цена</script>")
            self.db.record(c,self.tid,1,"assistant","1200 рублей","reply:1:sample")
            self.db.enqueue(c,self.tid,1,"1200 рублей",dedup="reply:1:sample")
            c.execute("UPDATE outbox SET sent=1 WHERE dedup=?",("reply:1:sample",))
            c.execute("INSERT INTO offers(tenant_id,service_id,amount,first_day,last_day) VALUES(?,?,?,?,?)",(self.tid,self.sid,1200,self.day,self.day))
        from app import manual
        manual.add(self.db,self.tid,self.sid,self.day+"T10:00","Анна",peer=1)
        view=client.get(url)
        self.assertIn("1200 ₽",view.text)
        self.assertIn("VK принял",view.text)
        self.assertNotIn("<script>цена",view.text)
        self.assertNotIn("НЕ ПОКАЗЫВАТЬ",view.text)
        self.assertEqual(TestClient(create_app(self.db,False,public_only=True)).get(url).status_code,404)
        self.assertEqual(TestClient(create_app(self.db,False)).get(url).status_code,401)
    def test_movein_first_booking_from_contact_and_protected_changes(self):
        from app import transfer
        client=self.desk()
        txt="Лена;89234567890"
        _,key=transfer.batch(self.db,self.tid,txt,kind="people")
        transfer.batch(self.db,self.tid,txt,key,"people")
        ref=self.db.rows("SELECT ref FROM contacts")[0]["ref"]
        url=self.path+"/booking/new"
        self.assertIn(ref,client.get(url+"?ref="+ref).text)
        r=client.post(url,data=dict(client_name="Лена",contact_ref=ref,start=self.day+"T12:00",service_id=self.sid,csrf_token=self.csrf))
        self.assertIn("Карточка клиента",r.text)
        self.assertEqual(self.active()[0]["contact_ref"],ref)
        with self.assertRaises(ValueError):transfer.undo(self.db,self.tid,self.db.rows("SELECT id FROM imports")[0]["id"])
        with self.assertRaises(ValueError) as err:transfer.batch(self.db,self.tid,"bad\nbad")
        self.assertIn("Строка 2",str(err.exception))
        self.assertIn("Строка 1",str(err.exception))

    def test_movein_schedule_restore(self):
        client=self.desk()
        url=self.path+"/hours"
        old=self.db.tenant(self.tid)["hours"]
        client.post(url,data={"csrf_token":self.csrf,"hours_json":"{}"})
        version=self.db.rows("SELECT id FROM schedule_history")[0]["id"]
        self.assertIn("Вернуть график",client.get(self.path).text)
        data=dict(version=version,csrf_token=self.csrf)
        self.assertEqual(client.post(f"/studio/{self.second}/hours/restore",data=data).status_code,409)
        self.assertEqual(client.post(url+"/restore",data=data).status_code,200)
        self.assertEqual(self.db.tenant(self.tid)["hours"],old)
        self.assertEqual(client.post(url+"/restore",data=data).status_code,409)

    def test_movein_care_private_and_due(self):
        from app import onboarding
        public,a,_=self.master_client()
        operator=self.desk()
        url="/master-admin/care"
        self.assertEqual(public.get(url).status_code,404)
        self.assertIn("Мастер Анна",operator.get(url+"?scope=new").text)
        data=dict(note="Секретный комментарий",due="2020-01-01",csrf_token=self.csrf,revision=0)
        edit=url+"/"+str(a["draft_id"])
        self.assertEqual(operator.post(edit,data=data).status_code,200)
        self.assertEqual(operator.post(edit,data=data).status_code,409)
        self.assertIn(data["note"],operator.get(url+"?scope=due").text)
        tid=onboarding.connect(self.db,a["draft_id"],333,999,"key")
        view=public.get("/master")
        self.assertIn("Переезд и копия данных",view.text)
        self.assertNotIn(data["note"],view.text)
        self.assertIn(data["note"],operator.get(url+"?q=333").text)
        self.assertEqual(public.get(f"/studio/{tid}/import?kind=services").status_code,200)
        self.assertEqual(public.get(self.path+"/import").status_code,404)
        self.assertEqual(public.get(self.path+"/import/template").status_code,404)
    def test_transfer_conflicts_and_price(self):
        from app.transfer import batch
        from datetime import date
        d=date.fromisoformat(self.day).strftime("%d.%m.%Y")
        raw=f"{d};14:00;Оля;Маникюр;+7000\n{d}\t10:00\tАня\tМаникюр"
        rows,key=batch(self.db,self.tid,raw)
        self.assertFalse(self.active())
        with self.assertRaises(ValueError):batch(self.db,self.tid,raw.replace("Оля","Лена"),key)
        self.book()
        with self.assertRaises(ValueError):batch(self.db,self.tid,raw,key)
        self.assertEqual(len(self.active()),1)
        with self.assertRaises(ValueError):batch(self.db,self.tid,raw.replace("10:00","14:30"))
        raw=raw.replace("10:00","16:00")
        _,key=batch(self.db,self.tid,raw)
        batch(self.db,self.tid,raw,key)
        self.assertEqual(len(self.active()),3)
        with self.assertRaises(ValueError):batch(self.db,self.tid,raw,key)
        self.assertFalse(self.db.rows("SELECT * FROM outbox"))
    def test_early_warning(self):
        from app.readiness import issues
        t=self.db.tenant(self.tid)
        with self.db.tx(True) as c:
            self.db.enqueue(c,self.tid,1,"text")
        self.assertFalse(any("трёх минут" in x for x in issues(self.db,t,utcnow())))
        self.assertTrue(any("трёх минут" in x for x in issues(self.db,t,utcnow()+timedelta(minutes=4))))
    def test_opening_alert_after_cancellation(self):
        from app import manual,readiness
        client=self.desk()
        aid=manual.add(self.db,self.tid,self.sid,self.day+"T10:00","Оля")
        client.post(self.path+"/waiting",data=dict(sid=self.sid,contact="123",name="Анна",wanted=self.day,earliest="10:00",latest="10:30",csrf_token=self.csrf))
        t=self.db.tenant(self.tid)
        readiness.notify_openings(self.db,t)
        self.assertFalse(self.db.rows("SELECT * FROM outbox"))
        manual.change(self.db,self.tid,aid)
        for _ in range(2):readiness.notify_openings(self.db,t)
        self.assertEqual(self.db.rows("SELECT peer FROM outbox"),[{"peer":999}])
        self.assertFalse(self.active())
    def test_missing_reply_events(self):
        from app.readiness import check_vk
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET token='sample' WHERE id=?",(self.tid,))
        with patch("builtins.print"),patch("httpx.Client"),patch("app.vk.api",return_value={"events":{"message_new":1}}) as api_mock:
            self.assertFalse(check_vk(self.db))
            api_mock.return_value["events"]["message_reply"]=1
            self.assertTrue(check_vk(self.db))
    def test_inbox_dedup(self):
        event={"type":"message_new","event_id":"x","object":{"message":{"from_id":1,"peer_id":1,"text":"Привет"}}}
        t=self.db.tenant(self.tid)
        receive(self.db,t,[event,event],"22")
        a=Agent(self.db,Mock(return_value=Decision(kind="answer",answer="Здравствуйте")))
        drain_inbox(self.db,a,t);drain_inbox(self.db,a,t)
        self.assertEqual(a.model.call_count,1)
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),1)
        self.assertEqual(self.db.tenant(self.tid)["cursor"],"22")
    def test_stale_poll_cannot_overwrite_new_token_and_gap_visible(self):
        from app.rotate_vk import rotate
        t=self.db.tenant(self.tid)
        rotate(self.db,t["group_id"],"new-token")
        self.assertFalse(receive(self.db,t,[],"old-cursor"))
        self.assertIsNone(self.db.tenant(self.tid)["cursor"])
        t=self.db.tenant(self.tid)
        self.assertTrue(receive(self.db,t,[],"new-cursor",gap=True))
        self.assertEqual(self.db.tenant(self.tid)["cursor"],"new-cursor")
        self.assertIsNotNone(self.db.tenant(self.tid)["poll_gap_at"])
        from app.reporter import snapshot
        self.assertEqual(snapshot(self.db)["vk_gap_unreviewed"],1)

    def test_inbox_poison_is_quarantined_other_dialog_continues(self):
        def event(peer,key):
            return {"type":"message_new","event_id":key,"object":{"message":{"from_id":peer,"peer_id":peer,"text":"Привет"}}}
        t=self.db.tenant(self.tid)
        receive(self.db,t,[event(1,"bad"),event(2,"good")],"10")
        a=Mock()
        a.process.side_effect=[RuntimeError("bad"),RuntimeError("bad"),RuntimeError("bad"),None]
        for i in range(3):
            drain_inbox(self.db,a,t)
            if i<2:
                self.assertEqual(a.process.call_count,i+1)
                with self.db.tx(True) as c:c.execute("UPDATE inbox SET retry_at='' WHERE event_key='bad'")
        rows=self.db.rows("SELECT done,attempts FROM inbox ORDER BY id")
        self.assertEqual(rows,[{"done":2,"attempts":3},{"done":1,"attempts":0}])
        self.assertEqual(a.process.call_args.args[1],2)
        self.assertEqual(self.db.rows("SELECT peer FROM attention"),[{"peer":1}])
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),1)
        self.assertEqual(self.db.rows("SELECT peer FROM handoff"),[{"peer":1}])

    def test_pause_during_model_call_keeps_event_pending(self):
        t=self.db.tenant(self.tid)
        event={"type":"message_new","event_id":"pause","object":{"message":{"from_id":1,"peer_id":1,"text":"Привет"}}}
        receive(self.db,t,[event],"7")
        def model(tid,ctx):
            with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=0 WHERE id=?",(tid,))
            return Decision(kind="answer",answer="Здравствуйте")
        drain_inbox(self.db,Agent(self.db,model),t)
        self.assertEqual(self.db.rows("SELECT done,attempts FROM inbox"),[{"done":0,"attempts":0}])
        self.assertEqual(self.db.rows("SELECT * FROM outbox"),[])
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=1 WHERE id=?",(self.tid,))
        drain_inbox(self.db,Agent(self.db,Mock(return_value=Decision(kind="answer",answer="Привет"))),t)
        self.assertEqual(self.db.rows("SELECT done FROM inbox"),[{"done":1}])
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),1)

    def test_outbox_retry_preserves_peer_order_and_random_id(self):
        t=self.db.tenant(self.tid)
        with self.db.tx(True) as c:
            self.db.enqueue(c,self.tid,1,"first")
            self.db.enqueue(c,self.tid,1,"second")
            self.db.enqueue(c,self.tid,2,"other")
        sends=[]
        def send(client,tenant,method,**p):
            sends.append(p)
            if p["message"]=="first" and len([x for x in sends if x["message"]=="first"])==1:raise RuntimeError()
        with patch("app.vk.api",side_effect=send):
            drain_outbox(self.db,None,t)
            self.assertEqual([p["message"] for p in sends],["first","other"])
            self.assertEqual(self.db.rows("SELECT sent,attempts FROM outbox ORDER BY id"),[{"sent":0,"attempts":1},{"sent":0,"attempts":0},{"sent":1,"attempts":0}])
            with self.db.tx(True) as c:c.execute("UPDATE outbox SET retry_at='' WHERE sent=0")
            drain_outbox(self.db,None,t);drain_outbox(self.db,None,t)
        self.assertEqual([p["message"] for p in sends],["first","other","first","second"])
        self.assertEqual(sends[0]["random_id"],sends[2]["random_id"])

    def test_model_outage_gate_recovers_and_does_not_bill_skips(self):
        import httpx
        from app.agent import Model,ModelError
        env={"LLM_BASE_URL":"https://api.example.com/v1","LLM_API_KEY":"fake","LLM_MODEL":"fake"}
        times=[100.]
        calls=[]
        def handler(request):
            calls.append(request)
            if len(calls)==1:return httpx.Response(402,json={"error":{"message":"balance"}})
            return httpx.Response(200,json={"choices":[{"message":{"content":'{"kind":"answer","answer":"OK"}'}}]})
        def client(*args,**kwargs):return real_client(transport=httpx.MockTransport(handler))
        real_client=httpx.Client
        with patch.dict(os.environ,env),patch("app.agent.time.monotonic",side_effect=lambda:times[0]),patch("app.agent.httpx.Client",side_effect=client):
            m=Model(self.db)
            with self.assertRaisesRegex(ModelError,"402"):m(self.tid,{})
            with self.assertRaisesRegex(ModelError,"пауза"):m(self.second,{})
            self.assertEqual(len(calls),1)
            times[0]=161
            self.assertEqual(m(self.second,{}).answer,"OK")
            self.assertEqual(m(self.tid,{}).answer,"OK")
        self.assertEqual(len(self.db.rows("SELECT * FROM metrics")),3)

    def test_worker_lanes_start_independently_and_supervisor_recovers(self):
        import threading
        from app.vk import Workers
        w=Workers(self.db,Mock())
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET token='fake' WHERE id=?",(self.tid,))
        ready={name:threading.Event() for name in ("poll","process","deliver")}
        def lane(name):
            def run(tid):
                ready[name].set();w.stop.wait(2)
            return run
        w.poll=lane("poll");w.process=lane("process");w.deliver=lane("deliver")
        try:
            w.supervise_once()
            self.assertTrue(all(v.wait(1) for v in ready.values()))
            self.assertEqual(len(w.threads),3)
        finally:
            w.stop.set()
            for thread in w.threads.values():thread.join(2)
        w=Workers(self.db,Mock())
        calls=[]
        def cycle():
            calls.append(1)
            if len(calls)==1:raise RuntimeError("db temporarily down")
            w.stop.set()
        w.supervise_once=cycle
        with patch.object(w.stop,"wait",return_value=False):w.supervise()
        self.assertEqual(len(calls),2)
        self.assertIsNone(w.supervisor_error)

    def test_operator_queue_review_is_scoped_and_explicit(self):
        t=self.db.tenant(self.tid)
        receive(self.db,t,[],"10",gap=True)
        with self.db.tx(True) as c:
            self.db.enqueue(c,self.tid,1,"unsent")
            self.db.enqueue(c,self.second,1,"other")
            c.execute("UPDATE outbox SET attempts=1,retry_at=?",(stamp(utcnow()+timedelta(minutes=5)),))
        row=self.db.rows("SELECT id FROM outbox WHERE tenant_id=?",(self.tid,))[0]
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"secret"}):
            client=TestClient(create_app(self.db,False));client.auth=("admin","secret")
            page=client.get(f"/studio/{self.tid}")
            self.assertIn("Не доставлено сообщение",page.text)
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',page.text)[1]
            url=f"/studio/{self.tid}/outbox/{row['id']}/review"
            self.assertEqual(client.post(url,data={"csrf_token":csrf}).status_code,400)
            self.assertEqual(client.post(url.replace(f"/studio/{self.tid}/",f"/studio/{self.second}/"),data={"csrf_token":csrf,"confirmed":1}).status_code,409)
            self.assertEqual(client.post(url,data={"csrf_token":csrf,"confirmed":1},follow_redirects=False).status_code,303)
            gap=self.db.tenant(self.tid)["poll_gap_at"]
            client.post(f"/studio/{self.tid}/gap-reviewed",data={"csrf_token":csrf,"gap_at":gap})
        self.assertEqual(self.db.rows("SELECT sent FROM outbox ORDER BY id"),[{"sent":2},{"sent":0}])
        self.assertIsNone(self.db.tenant(self.tid)["poll_gap_at"])

    def test_manual_booking_calendar_conflicts_and_preserves_conditions(self):
        from app.manual import add,change,close_time,open_time
        # Master can accept a phone booking while AI is paused.
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=0 WHERE id=?",(self.tid,))
        aid=add(self.db,self.tid,self.sid,self.day+"T10:15","Анна")
        self.assertEqual(self.active()[0]["client_name"],"Анна")
        self.assertEqual(self.active()[0]["peer"],0)
        with self.db.tx(True) as c:c.execute("UPDATE tenants SET enabled=1 WHERE id=?",(self.tid,))
        self.assertFalse(self.book(peer=1)[1])
        self.assertTrue(self.book(self.second,peer=1,sid=self.sid2)[1])
        self.assertNotIn(self.start,self.db.available(self.tid,self.sid,self.day))
        with self.assertRaises(ValueError):close_time(self.db,self.tid,self.day+"T10:00",self.day+"T12:00")
        bid=close_time(self.db,self.tid,self.day+"T13:00",self.day+"T15:00")
        with self.assertRaises(ValueError):change(self.db,self.tid,aid,self.day+"T13:00")
        self.assertEqual(self.active()[0]["id"],aid)
        with self.assertRaises(ValueError):open_time(self.db,self.second,bid)
        open_time(self.db,self.tid,bid)
        self.db.service(self.tid,"Маникюр",2200,60)
        moved=change(self.db,self.tid,aid,self.day+"T13:15")
        row=self.active()[0]
        self.assertEqual((row["id"],row["price"],row["client_name"]),(moved,1800,"Анна"))
        from app.store import parse_dt
        self.assertEqual(parse_dt(row["end"])-parse_dt(row["start"]),timedelta(minutes=90))
        with self.assertRaises(ValueError):change(self.db,self.second,moved,None)
        change(self.db,self.tid,moved,None)
        self.assertEqual(self.active(),[])
        self.assertEqual(self.db.rows("SELECT * FROM outbox"),[])

    def test_web_manual_booking_and_block(self):
        with patch.dict(os.environ,{"ADMIN_PASSWORD":"secret"}):
            client=TestClient(create_app(self.db,False));client.auth=("admin","secret")
            base=f"/studio/{self.tid}"
            home=client.get(base)
            csrf=re.search(r'name="csrf_token" value="([^"]+)"',home.text)[1]
            self.assertIn("+ Запись",home.text)
            self.assertEqual(client.get(base+"/booking/new").status_code,200)
            data={"csrf_token":csrf,"service_id":self.sid,"start":self.day+"T10:00","client_name":"Анна","peer":123,"notify":1}
            r=client.post(base+"/booking/new",data=data,follow_redirects=False)
            self.assertEqual(r.status_code,303)
            url=r.headers["location"]
            self.assertIn("Анна",client.get(url).text)
            self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),1)
            self.assertEqual(client.get(url.replace(base,f"/studio/{self.second}")).status_code,404)
            self.assertIn(url,client.get(base+"?week="+self.day).text)
            r=client.post(url+"/move",data={"csrf_token":csrf,"start":self.day+"T12:00","notify":1},follow_redirects=False)
            self.assertEqual(r.status_code,303)
            url=r.headers["location"]
            self.assertEqual(client.post(url+"/cancel",data={"csrf_token":csrf}).status_code,400)
            self.assertEqual(client.post(url+"/cancel",data={"csrf_token":csrf,"confirmed":1,"notify":1},follow_redirects=False).status_code,303)
            self.assertFalse(self.active())
            r=client.post(base+"/block/new",data={"csrf_token":csrf,"start":self.day+"T10:00","end":self.day+"T12:00"},follow_redirects=False)
            self.assertEqual(r.status_code,303)
            bid=self.db.rows("SELECT id FROM blocks")[0]["id"]
            self.assertIn("Открыть для записи",client.get(base+f"/block/{bid}").text)
            self.assertEqual(client.post(base+f"/block/{bid}/open",data={"csrf_token":csrf},follow_redirects=False).status_code,303)
            self.assertFalse(self.db.rows("SELECT * FROM blocks"))
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox")),3)

    def test_restart_persistence(self):
        self.book()
        renewed=Store(self.db.path,self.schema or "public")
        self.assertEqual(len(renewed.rows("SELECT * FROM appointments")),1)
    def test_demo_roles_and_402_attention(self):
        from app.agent import ModelError, dialog_link
        group=244643963
        demo=self.db.create(group,"Demo",owner_id=999,hours=self.hours)
        m=Mock(side_effect=ModelError("HTTP 402: недостаточно средств"))
        a=Agent(self.db,m)
        a.process(demo,999,"Сколько стоит маникюр?","d1",from_owner=True)
        self.assertFalse(m.call_args.args[1]["verified_owner"])
        rows=self.db.rows("SELECT body FROM outbox WHERE tenant_id=? ORDER BY id",(demo,))
        self.assertIn("КЛИЕНТ",rows[0]["body"])
        self.assertIn("МАСТЕРУ",rows[1]["body"])
        self.assertIn("HTTP 402",rows[1]["body"])
        self.assertIn(dialog_link(group,999),rows[1]["body"])
        self.assertEqual(len(self.db.rows("SELECT * FROM attention WHERE tenant_id=?",(demo,))),1)
        self.assertEqual(len(self.db.search_history(demo,"МАНИКЮР")),1)
        a.process(demo,999,"/мастер Что в расписании?","d2",from_owner=True)
        self.assertTrue(m.call_args.args[1]["verified_owner"])
        self.assertEqual(len(m.call_args.args[1]["history"]),0)
        self.assertEqual(len(self.db.rows("SELECT * FROM outbox WHERE tenant_id=?",(demo,))),3)
        self.assertIn("МАСТЕР",self.db.rows("SELECT body FROM outbox WHERE tenant_id=? ORDER BY id DESC LIMIT 1",(demo,))[0]["body"])
        self.assertFalse(self.db.search_history(self.second,"маникюр"))
    def test_model_error_and_public_report_redact(self):
        import httpx
        from app.agent import model_error
        from app.reporter import snapshot
        secret="secret-key-123"
        r=httpx.Response(401,json={"error":{"message":"sensitive "+secret,"type":"authentication_error"}},request=httpx.Request("POST","https://api.example.com"))
        try:r.raise_for_status()
        except httpx.HTTPStatusError as exc:message=model_error(exc)
        self.assertIn("HTTP 401",message)
        self.assertNotIn(secret,message)
        with self.db.tx(True) as c:c.execute("INSERT INTO metrics(tenant_id,created,model,error,elapsed) VALUES(?,?,?,?,?)",(self.tid,stamp(utcnow()),"deepseek-flash",message,1.2))
        result=json.dumps(snapshot(self.db))
        self.assertIn("HTTP 401",result)
        self.assertNotIn(secret,result)
        self.assertNotIn("authentication_error",result)
    def test_yandex_json_mode_and_plain_fallback(self):
        import httpx
        from app.agent import Model
        calls=[]
        def handler(request):
            payload=json.loads(request.content)
            calls.append(payload)
            self.assertEqual(str(request.url),"https://ai.api.cloud.yandex.net/v1/chat/completions")
            self.assertEqual(request.headers["OpenAI-Project"],"test-folder")
            self.assertEqual(payload["model"],"gpt://test-folder/yandexgpt-5.1")
            if "response_format" in payload:
                self.assertEqual(payload["response_format"],{"type":"json_object"})
                return httpx.Response(400,json={"error":{"message":"unsupported response_format"}})
            return httpx.Response(200,json={"choices":[{"message":{"content":"```json\n{\"kind\":\"answer\",\"answer\":\"1800 ₽\"}\n```"}}],"usage":{"prompt_tokens":10,"completion_tokens":5}})
        client=httpx.Client(transport=httpx.MockTransport(handler))
        env={"LLM_BASE_URL":"https://ai.api.cloud.yandex.net/v1","LLM_API_KEY":"fake","LLM_MODEL":"gpt://test-folder/yandexgpt-5.1","LLM_PROJECT":"test-folder"}
        with patch.dict(os.environ,env),patch("app.agent.httpx.Client",return_value=client):
            m=Model(self.db)
            self.assertEqual(m(self.tid,{"message":"Сколько стоит?"}).answer,"1800 ₽")
            self.assertEqual(m.yandex_format,"text")
        with patch("app.agent.httpx.Client",return_value=httpx.Client(transport=httpx.MockTransport(handler))):
            self.assertEqual(m(self.tid,{"message":"Еще?"}).answer,"1800 ₽")
        self.assertEqual(len(calls),3)
        self.assertNotIn("response_format",calls[2])
        rows=self.db.rows("SELECT error,input,output FROM metrics")
        self.assertEqual(len(rows),2)
        self.assertTrue(all(r["error"] is None and r["input"]==10 and r["output"]==5 for r in rows))

    def test_yandex_validation_and_error_classification(self):
        import httpx
        from app.agent import Model,ModelError
        from app.reporter import snapshot
        env={"LLM_BASE_URL":"https://ai.api.cloud.yandex.net/v1","LLM_API_KEY":"fake","LLM_MODEL":"gpt://test-folder/yandexgpt-5.1","LLM_PROJECT":"test-folder"}
        for status,body,expected in [
            (402,{"error":{"message":"balance exhausted"}},"HTTP 402"),
            (400,{"error":{"message":"unknown model secret-value"}},"HTTP 400"),
            (200,{"choices":[{"message":{"content":"{\"kind\":\"unknown\"}"}}]},"ValidationError"),
        ]:
            calls=[]
            def handler(request):
                calls.append(request)
                return httpx.Response(status,json=body)
            with patch.dict(os.environ,env),patch("app.agent.httpx.Client",return_value=httpx.Client(transport=httpx.MockTransport(handler))):
                with self.assertRaisesRegex(ModelError,expected):Model(self.db)(self.tid,{"message":"Привет"})
            self.assertEqual(len(calls),1)
        report=json.dumps(snapshot(self.db))
        self.assertIn("HTTP 400 (model)",report)
        self.assertNotIn("secret-value",report)
        self.assertNotIn("test-folder",report)

    def test_pilot_report_only_demo_owner_actual_delivery_and_decision(self):
        from app.reporter import pilot_snapshot
        demo=self.db.create(244643963,"Demo",owner_id=999,hours=self.hours)
        self.db.service(demo,"Маникюр",1800,90)
        t=self.db.tenant(demo)
        def incoming(peer,key,body):
            return {"type":"message_new","event_id":key,"object":{"message":{"from_id":peer,"peer_id":peer,"date":123,"text":body}}}
        events=[incoming(999,"demo1","Сколько стоит?"),incoming(333,"other","Чужая переписка"),
                incoming(999,"demo2","/мастер Что в расписании?")]
        a=Agent(self.db,Mock(side_effect=[Decision(kind="answer",answer="1800 ₽"),
                      Decision(kind="handoff"),Decision(kind="schedule")]))
        receive(self.db,t,events,"1")
        drain_inbox(self.db,a,t)
        Agent(self.db,Mock(return_value=Decision(kind="answer",answer="Другой ответ"))).process(self.tid,999,"Другая студия","foreign",from_owner=True)
        with self.db.tx(True) as c:
            c.execute("UPDATE outbox SET sent=1 WHERE dedup=?",(f"reply:{demo}:demo1",))
        report=pilot_snapshot(self.db)
        self.assertEqual([r["incoming"] for r in report["turns"]],["Сколько стоит?","/мастер Что в расписании?"])
        self.assertEqual(report["turns"][0]["decision"]["kind"],"answer")
        self.assertIn("1800 ₽",report["turns"][0]["outgoing"][0]["text"])
        self.assertTrue(report["turns"][0]["outgoing"][0]["sent"])
        self.assertFalse(report["turns"][1]["outgoing"][0]["sent"])
        self.assertTrue(report["latest_model_context"]["verified_owner"])
        self.assertEqual(report["latest_model_context"]["message"],"Что в расписании?")
        self.assertNotIn("Чужая переписка",json.dumps(report,ensure_ascii=False))
        self.assertNotIn("Другая студия",json.dumps(report,ensure_ascii=False))
        self.assertEqual(len(self.db.rows("SELECT * FROM pilot_trace")),2)
        with self.db.tx(True) as c:c.execute("DELETE FROM pilot_trace")
        historical=pilot_snapshot(self.db)
        self.assertEqual(historical["turns"][0]["incoming"],"Сколько стоит?")
        self.assertTrue(historical["turns"][0]["outgoing"][0]["sent"])
        self.assertIsNone(historical["latest_model_context"])

    def test_vk_rotation_does_not_change_other_tenant(self):
        from app.rotate_vk import rotate
        with self.db.tx(True) as c:
            c.execute("UPDATE tenants SET token=?,cursor=? WHERE id=?",("old","12",self.tid))
        rotate(self.db,111,"new-fake-key")
        t=self.db.tenant(self.tid)
        self.assertEqual(t["token"],"new-fake-key")
        self.assertIsNone(t["cursor"])
        self.assertEqual(t["owner_id"],999)
        self.assertEqual(self.db.tenant(self.second)["token"],"")
        self.assertEqual(self.db.services(self.tid)[0]["price"],1800)
        with self.assertRaises(ValueError):rotate(self.db,111,"")
    def test_vk_error_diagnostic_redacts_secret(self):
        import httpx
        token="vk1.a.example_secret"
        t={"token":token}
        def handler(request):
            return httpx.Response(200,json={"error":{"error_code":15,"error_msg":"Access denied "+token,"request_params":[{"key":"access_token","value":token}]}})
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaises(VKError) as cm:
                api(client,t,"groups.getLongPollServer",group_id=111)
        hint=vk_hint(cm.exception)
        self.assertIn("15",hint)
        self.assertIn("Access denied",hint)
        self.assertNotIn(token,hint)
        self.assertIn("Нет доступа",hint)
    def test_legacy_migration(self):
        if not self.db.pg:self.skipTest("Migration requires a real PostgreSQL service")
        from app.migrate import migrate
        old=Store(Path(self.temp.name)/"old.sqlite")
        tid=old.create(444,"Legacy",token="secret",hours=self.hours)
        old.service(tid,"Маникюр",500,60)
        with self.db.tx(True) as c:
            c.execute("DELETE FROM services")
            c.execute("DELETE FROM tenants")
        migrate(self.db,old.path)
        self.assertEqual(self.db.tenant(tid)["token"],"secret")
        self.assertEqual(self.db.services(tid)[0]["price"],500)
        migrate(self.db,old.path)
        self.assertEqual(len(self.db.rows("SELECT * FROM tenants")),1)
        self.assertGreater(self.db.create(555,"New"),tid)
    def test_web_admin(self):
        os.environ["ADMIN_PASSWORD"]="test-secret"
        client=TestClient(create_app(self.db,False))
        self.assertEqual(client.get("/").status_code,401)
        self.assertEqual(client.get("/health").status_code,200)
        self.assertEqual(client.get("/",auth=("admin","test-secret")).status_code,200)
        self.assertEqual(client.get(f"/studio/{self.tid}",auth=("admin","test-secret")).status_code,200)
        self.assertIn("Проверить подключение VK",client.get(f"/studio/{self.tid}",auth=("admin","test-secret")).text)
        self.assertEqual(client.get(f"/studio/{self.tid}/dialogs",auth=("admin","test-secret")).status_code,200)
        self.assertEqual(client.post(f"/studio/{self.tid}/service",auth=("admin","test-secret"),data={"name":"X","price":1,"minutes":30,"csrf_token":"bad"}).status_code,403)

if __name__=="__main__":unittest.main()
