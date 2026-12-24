import unittest
import time

from fastapi.testclient import TestClient

from main import app
from admin import _report_sessions
from database import db


class AllergyDirectoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        with db.engine.connect() as conn:
            admin_id = conn.execute(
                __import__("sqlalchemy").text("SELECT id FROM admin_users ORDER BY id LIMIT 1")
            ).scalar()
        cls.token = "allergy-test-token"
        _report_sessions[cls.token] = (admin_id, time.monotonic() + 60)

    def test_public_directory_contains_named_allergies(self):
        response = self.client.get("/allergies")

        self.assertEqual(response.status_code, 200)
        values = response.json()
        self.assertTrue(values)
        self.assertTrue(all({"id", "name", "description"} <= set(item) for item in values))

    def test_admin_can_create_update_and_delete_allergy(self):
        created = self.client.post(
            "/admin/allergies",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"name": "Тестовая аллергия", "description": "Первичное описание"},
        )
        self.assertEqual(created.status_code, 200)
        allergy = created.json()
        self.assertEqual(allergy["name"], "Тестовая аллергия")

        updated = self.client.put(
            f"/admin/allergies/{allergy['id']}",
            headers={"Authorization": f"Bearer {self.token}"},
            json={"name": "Изменённая аллергия", "description": "Новое описание"},
        )
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["description"], "Новое описание")

        deleted = self.client.delete(
            f"/admin/allergies/{allergy['id']}",
            headers={"Authorization": f"Bearer {self.token}"},
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["success"])


if __name__ == "__main__":
    unittest.main()
