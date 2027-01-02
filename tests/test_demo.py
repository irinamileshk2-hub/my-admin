import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.demo import install
from app.agent import Decision

class Demo(unittest.TestCase):
    def setUp(self):
        app=FastAPI()
        with patch.dict("os.environ",{"DEMO_AI_DAILY":"0"}):
            install(app)
        self.client=TestClient(app)
        self.profile=dict(name="Студия",timezone="Asia/Krasnoyarsk",
            services=[dict(name="Маникюр",price=1500,minutes=90)],
            hours={str(i):[["10:00","14:00"],["15:00","20:00"]] for i in range(7)})
        self.key=self.start()["key"]

    def start(self):
        return self.client.post("/demo/start",json=self.profile).json()

    def do(self,kind,role="client",status=200,**kwargs):
        r=self.client.post("/demo/action",json=dict(key=self.key,kind=kind,role=role,**kwargs))
        self.assertEqual(r.status_code,status,r.text)
        return r.json()

    def test_journey(self):
        p=self.do("book")
        self.assertFalse(p["items"])
        self.assertNotIn("13:00",p["slots"])
        q=self.do("confirm",confirm=p["pending"]["11"])
        self.assertEqual([m["peer"] for m in q["messages"]],[11,22])
        self.assertNotIn("10:00",q["slots"])
        self.assertIn("10:00",self.start()["slots"])
        item=q["items"][0]["id"]
        m=self.do("move",booking_id=item,clock="15:00")
        self.assertNotIn("10:00",m["slots"])
        q=self.do("confirm",confirm=m["pending"]["11"])
        self.assertIn("10:00",q["slots"])
        self.assertNotIn("15:00",q["slots"])
        stale=self.do("cancel",booking_id=item)
        self.assertFalse(stale["pending"])
        p=self.do("cancel",booking_id=q["items"][0]["id"])
        q=self.do("confirm",confirm=p["pending"]["11"])
        self.assertFalse(q["items"])
        self.assertIn("15:00",q["slots"])

    def test_master(self):
        self.do("price",price=50,status=403)
        p=self.do("price","master",price=2000)
        q=self.do("confirm","master",confirm=p["pending"]["22"])
        self.assertEqual(q["services"][0]["price"],2000)
        p=self.do("block","master")
        q=self.do("confirm","master",confirm=p["pending"]["22"])
        self.assertNotIn("10:30",q["slots"])
        self.assertIn("11:00",q["slots"])
        self.do("schedule","master")
        self.do("chat",text="Привет",status=429)
        self.key="x"*40
        self.do("view",status=410)

    def test_opt_in(self):
        app=FastAPI()
        with patch.dict("os.environ",{"DEMO_AI_DAILY":"1","LLM_API_KEY":"dummy"}):
            install(app)
            self.client=TestClient(app)
            self.key=self.start()["key"]
            with patch("app.agent.Model.__call__",return_value=Decision(kind="answer",answer="Добрый день")):
                self.assertEqual(self.do("chat",text="Привет")["messages"][0]["body"],"Добрый день")
                self.do("chat",text="Привет",status=429)

    def test_lead_saves_profile_only_once(self):
        from app import pilot
        from app.store import Store
        from tempfile import TemporaryDirectory
        import json
        with TemporaryDirectory() as folder:
            db=Store(folder+"/test.sqlite")
            for _ in range(2):
                pilot.save_lead(db,"Анна",pilot.SPECIALTIES[0],"https://vk.ru/id123","",json.dumps(self.profile))
            rows=db.rows("SELECT profile FROM onboarding JOIN pilot_leads ON onboarding.id=pilot_leads.draft_id")
            self.assertEqual(len(rows),1)
            self.assertEqual(json.loads(rows[0]["profile"])["hours"],self.profile["hours"])

    def test_public_only(self):
        from app.main import create_app
        from app.store import Store
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            db=Store(folder+"/primary.sqlite")
            site=TestClient(create_app(db,False,True))
            home=site.get("/").text
            for label in ('id="quick"','Примеры работы помощника','Ваше расписание','Сообщение мастеру','/demo/hands.webp'):
                self.assertIn(label,home)
            image=site.get("/demo/hands.webp")
            self.assertEqual(image.headers["content-type"],"image/webp")
            self.assertEqual(image.content[8:12],b"WEBP")
            r=site.post("/demo/start",json=self.profile)
            self.assertEqual(r.status_code,200)
            self.assertEqual(site.post("/demo/action",json=dict(key=r.json()["key"],kind="book")).status_code,200)
            self.assertFalse(db.rows("SELECT id FROM tenants"))
            self.assertFalse(db.rows("SELECT id FROM outbox"))
            self.assertEqual(TestClient(create_app(db,False)).post("/demo/start",json=self.profile).status_code,404)

    def test_preview_variants(self):
        from app.main import create_app
        from app.store import Store
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            db=Store(folder+"/primary.sqlite")
            site=TestClient(create_app(db,False,True))
            for i in range(1,5):
                response=site.get(f"/primer{i}")
                self.assertEqual(response.status_code,200)
                self.assertIn(f'<html lang="ru" data-style="{i}">',response.text)
                self.assertIn("noindex",response.headers["X-Robots-Tag"])
                self.assertIn('href="https://productionai.ru/#setup"',response.text)
            self.assertEqual(site.get("/primers").status_code,200)
            self.assertEqual(site.get("/primer5").status_code,404)
            self.assertNotIn('data-style="1"',site.get("/").text)
            self.assertEqual(TestClient(create_app(db,False)).get("/primer1").status_code,404)
