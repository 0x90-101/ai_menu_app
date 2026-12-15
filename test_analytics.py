import time
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from main import app
from admin import db, _report_sessions


class ReportTest(unittest.TestCase):
    def test_paid_totals_and_portions(self):
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            for stmt in (
                "CREATE TABLE admin_users(id INTEGER,role TEXT)",
                "INSERT INTO admin_users VALUES (1,'superuser')",
                "CREATE TABLE orders(id INTEGER,created_at TEXT,status TEXT,total_price REAL)",
                "CREATE TABLE dishes(id INTEGER,name TEXT)",
                "INSERT INTO dishes VALUES(1,'Суп')",
                "CREATE TABLE order_items(order_id INTEGER,dish_id INTEGER)",
                "INSERT INTO order_items VALUES(1,1),(1,1),(1,NULL),(2,1),(3,1)",
            ):
                conn.exec_driver_sql(stmt)
            today = datetime.now().date()
            conn.exec_driver_sql("INSERT INTO orders VALUES(?,?,?,?)", [
                (1, str(today), "Оплачен", 750),
                (2, str(today), "новый", 650),
                (3, str(today-timedelta(days=7)), "Оплачен", 800),
            ])
        with patch.object(db, "engine", engine), patch.dict(
            _report_sessions, {"test": (1, time.monotonic()+60)}
        ), TestClient(app) as api:
            path = "/admin/analytics?days=7"
            self.assertEqual(api.get(path).status_code, 401)
            report = api.get(path, headers={"Authorization":"Bearer test"}).json()
            self.assertEqual(len(report["daily"]), 7)
            self.assertEqual(sum(row["sales"] for row in report["daily"]), 750)
            self.assertEqual(sum(row["orders"] for row in report["daily"]), 1)
            self.assertEqual(report["top"], [{"name":"Суп","count":2}])
