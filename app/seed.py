"""Idempotent creation of the explicitly named demo studio."""
import os
from .store import Store

def main():
    db=Store(os.environ["DB_PATH"])
    group=int(os.getenv("DEMO_GROUP_ID","244643963"))
    if db.rows("SELECT id FROM tenants WHERE group_id=?",(group,)):
        print("DEMO_ALREADY_EXISTS");return
    tid=db.create(group,"Демонстрационная студия красоты",os.getenv("DEMO_VK_TOKEN",""),
        int(os.getenv("DEMO_OWNER_ID","0")),hours={str(i):["09:00","19:00"] for i in range(7)},
        faq="Это демонстрационная студия. Записи тестовые, реальных услуг нет. Все цены и расписание приведены для демонстрации. Уточняйте детали у владельца группы.")
    for name,price,minutes in [("Маникюр",1200,60),("Маникюр с покрытием",1800,90),("Педикюр",2200,90),("Наращивание ногтей",2500,120)]:
        db.service(tid,name,price,minutes)
    print("DEMO_CREATED",tid)

if __name__=="__main__":main()
