import json
import time
import unittest
from unittest.mock import Mock, patch

import requests
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from gigachat_client import CHAT, OAUTH, GigaChatClient
from main import app


def response(payload, status=200):
    return Mock(status_code=status, json=Mock(return_value=payload))


def token(value="test-token"):
    return response(
        {"access_token": value, "expires_at": int(time.time() + 1800) * 1000}
    )


def answer(text):
    return response({"choices": [{"message": {"content": text}}]})


class Recommendations(unittest.TestCase):
    def setUp(self):
        engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            for stmt in (
                "CREATE TABLE dishes (id INTEGER, name TEXT, description TEXT, price REAL, is_available BOOLEAN)",
                "INSERT INTO dishes VALUES (1,'Омлет','Яйца',300,1),(2,'Салат','',450,1),(3,'Суп','',350,0)",
                "CREATE TABLE dish_tags (id INTEGER, name TEXT)",
                "INSERT INTO dish_tags VALUES (1,'без молока'),(2,'вегетарианство')",
                "CREATE TABLE dish_tag_map (dish_id INTEGER, tag_id INTEGER)",
                "INSERT INTO dish_tag_map VALUES (1,1),(2,1),(2,2)",
                "CREATE TABLE ingredients (id INTEGER, name TEXT)",
                "INSERT INTO ingredients VALUES (1,'Яйцо'),(2,'Сыр'),(3,'Огурцы')",
                "CREATE TABLE dish_ingredients (dish_id INTEGER, ingredient_id INTEGER)",
                "INSERT INTO dish_ingredients VALUES (1,1),(1,2),(2,3)",
            ):
                conn.exec_driver_sql(stmt)
        self.enterContext(patch("airecomendation.db.engine", engine))
        self.giga = GigaChatClient()
        self.giga.credentials = "test-key"
        self.giga.verify = True
        self.enterContext(patch("airecomendation.client", self.giga))
        self.post = self.enterContext(patch("gigachat_client.requests.post"))
        self.api = self.enterContext(TestClient(app))

    def test_missing_credentials_only_affects_ai(self):
        self.giga.credentials = ""
        self.assertEqual(self.api.post("/test-login").status_code, 200)
        self.assertEqual(self.api.post("/recommendations", json={}).status_code, 503)
        self.post.assert_not_called()

    def test_allergy_excludes_entire_dish_before_model_and_after_model(self):
        self.post.side_effect = [
            token(),
            answer('{"items":[{"id":1,"score":1},{"id":2,"score":0.8}]}'),
        ]
        result = self.api.post(
            "/recommendations", json={"allergies": ["Молоко"], "tags": ["Ужин"]}
        )
        prompt = json.loads(
            self.post.call_args.kwargs["json"]["messages"][1]["content"]
        )
        self.assertEqual([d["id"] for d in prompt["menu"]], [2])
        self.assertEqual(prompt["preferences"], ["Ужин"])
        self.assertEqual([d["id"] for d in result.json()["items"]], [2])

    def test_missing_confirmation(self):
        self.assertEqual(
            self.api.post("/recommendations", json={"allergies": ["Рыба"]}).json(),
            {"items": []},
        )
        self.post.assert_not_called()

    def test_diet_is_positive_filter(self):
        self.post.side_effect = [token(), answer('{"items":[{"id":1,"score":1}]}')]
        result = self.api.post(
            "/recommendations", json={"restrictions": ["Вегетарианство"]}
        )
        self.assertEqual(result.status_code, 502)

    def test_menu_authoritative_and_token_reused(self):
        raw = (
            '{"items":[{"id":1,"score":0.2},{"id":2,"score":0.8,"price":0,"name":"fake"},'
            '{"id":3,"score":1},{"id":1,"score":0.5},{"id":999,"score":1}]}'
        )
        self.post.side_effect = [
            token(),
            answer("```json\n" + raw + "\n```"),
            answer(raw),
        ]
        for path in ["/recommendations", "/gigachat/?user_message=обед"]:
            items = self.api.post(path, json={"restrictions": ["Обычное"]}).json()[
                "items"
            ]
            self.assertEqual(
                [(i["name"], i["price"], i["score"]) for i in items],
                [("Салат", 450, 0.8), ("Омлет", 300, 0.5)],
            )
        self.assertEqual(
            [c.args[0] for c in self.post.call_args_list], [OAUTH, CHAT, CHAT]
        )
        for call in self.post.call_args_list:
            self.assertTrue(call.kwargs["verify"])
            self.assertIn("timeout", call.kwargs)

    def test_retry_401_once(self):
        self.post.side_effect = [
            token(),
            response({}, 401),
            token("new"),
            response({}, 401),
        ]
        result = self.api.post("/recommendations", json={})
        self.assertEqual(result.status_code, 503)
        self.assertEqual(
            self.post.call_args.kwargs["headers"]["Authorization"], "Bearer new"
        )
        self.assertEqual(self.post.call_count, 4)

    def test_bad_output(self):
        self.post.side_effect = [
            token(),
            answer("secret"),
            answer('{"items":[{"id":1,"score":9}]}'),
            response({}),
        ]
        for _ in range(3):
            result = self.api.post("/recommendations", json={})
            self.assertEqual(result.status_code, 502)
            self.assertNotIn("secret", result.text)

    def test_timeout(self):
        self.post.side_effect = requests.Timeout()
        self.assertEqual(self.api.post("/recommendations", json={}).status_code, 504)

    def test_budget_applies_to_each_dish_even_if_model_picks_only_one(self):
        pick = answer('{"items":[{"id":2,"score":1}]}')
        self.post.side_effect = [token(), pick, pick]
        for query in ({"budget": 450}, {}):
            with self.subTest(query=query):
                response = self.api.post("/recommendations", json=query)
                self.assertEqual([x["id"] for x in response.json()["items"]], [2, 1])

    def test_budget_too_low(self):
        self.assertEqual(self.api.post("/recommendations", json={"budget": 100}).json(), {"items": []})
        self.assertEqual(self.api.post("/recommendations", json={"budget": -1}).status_code, 422)
        self.post.assert_not_called()

    def test_safety_tag_is_not_treated_as_an_allergen_ingredient(self):
        from airecomendation import eligible, RecommendationRequest

        dish = {
            "name": "AI-ТЕСТ Омлет овощной",
            "description": "Состав: Яйцо | Теги: без молока",
            "tags": ["без молока"],
            "ingredients": ["Яйцо"],
        }
        self.assertTrue(eligible(dish, RecommendationRequest(allergies=["Молоко"])))
        dish["description"] = "Состав: Яйцо, сыр | Теги: без молока"
        self.assertFalse(eligible(dish, RecommendationRequest(allergies=["Молоко"])))

    def test_recommendations_are_sorted_by_price_descending(self):
        self.post.side_effect = [
            token(),
            answer('{"items":[{"id":1,"score":1},{"id":2,"score":0.9}]}'),
        ]
        result = self.api.post('/recommendations', json={})
        self.assertEqual([item['price'] for item in result.json()['items']], [450, 300])

    def test_demo_menu(self):
        import sqlite3
        from pathlib import Path
        from seed_menu import seed
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(Path(__file__).with_name("demo.sql").read_text(encoding="utf8"))
        with conn:
            self.assertEqual(seed(conn), 50)
        with conn:
            self.assertEqual(seed(conn), 0)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM dishes WHERE is_available").fetchone()[0], 53)
        from airecomendation import candidates, RecommendationRequest
        engine = create_engine("sqlite://", creator=lambda: conn)
        with patch("airecomendation.db.engine", engine):
            menu = candidates(RecommendationRequest(allergies=["Рыба"], restrictions=["ПП"]))
            self.assertEqual(len(menu), 45)
            self.assertFalse(any("лосос" in d["name"].lower() for d in menu.values()))
            self.assertTrue(all("Демо-рецепт" in d["description"] for d in menu.values()))
