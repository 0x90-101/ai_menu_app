import json
import os
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError

# При импорте приложение подключается к БД и обновляет теги меню.
with patch.dict(os.environ, DATABASE_URL="sqlite://"):
    import auth
    import airecomendation as menu

from gigachat_client import GigaChatClient


class RegistrationTests(unittest.TestCase):
    def test_minimum_password_length(self):
        with self.assertRaises(ValidationError):
            auth.RegisterRequest(email="guest@example.com", password="12345")
        request = auth.RegisterRequest(email="guest@example.com", password="123456")
        self.assertIsNone(request.birth_date)

    def test_age_changes_on_birthday(self):
        with patch.object(auth, "datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2025, 6, 10)
            self.assertEqual(auth.get_user_age("2000-06-11"), 24)
            self.assertEqual(auth.get_user_age("2000-06-10"), 25)

    def test_invalid_birth_dates(self):
        for date in ("2023-02-29", "31.12.1999", "1800-01-01", "2999-01-01"):
            with self.subTest(date=date), self.assertRaises(ValidationError):
                auth.RegisterRequest(email="guest@example.com", password="123456", birth_date=date)

    @patch.object(auth, "_create_user")
    @patch.object(auth, "_get_user_by_email", return_value={"id": 7})
    def test_duplicate_email_ignores_case(self, lookup, create):
        request = auth.RegisterRequest(email="Guest@example.com", password="123456")
        with self.assertRaises(HTTPException) as error:
            auth.register_user(request)
        self.assertEqual(error.exception.status_code, 400)
        lookup.assert_called_once_with("guest@example.com")
        create.assert_not_called()


@patch.object(auth, "SECRET_KEY", "unit-test-only-key")
@patch.object(auth, "ALGORITHM", "HS256")
class TokenTests(unittest.IsolatedAsyncioTestCase):
    claims = {"sub": "7", "email": "guest@example.com"}

    @patch.object(auth, "_get_user_by_email", return_value={"id": 7, "birth_date": "2000-01-01"})
    async def test_valid_token_returns_profile(self, lookup):
        user = await auth.get_current_user(auth._create_access_token(self.claims))
        lookup.assert_called_once_with("guest@example.com")
        self.assertEqual(user, {"user_id": "7", "email": "guest@example.com", "birth_date": "2000-01-01"})

    @patch.object(auth, "_get_user_by_email")
    async def test_invalid_tokens_rejected_before_lookup(self, lookup):
        tokens = {
            "expired": auth._create_access_token(self.claims, timedelta(minutes=-1)),
            "missing email": auth._create_access_token({"sub": "7"}),
            "missing subject": auth._create_access_token({"email": "guest@example.com"}),
            "malformed": "invalid",
        }
        for case, token in tokens.items():
            with self.subTest(case=case):
                with self.assertRaises(HTTPException) as error:
                    await auth.get_current_user(token)
                self.assertEqual(error.exception.status_code, 401)
                self.assertEqual(error.exception.headers["WWW-Authenticate"], "Bearer")
        lookup.assert_not_called()


class AllergyTests(unittest.TestCase):
    def setUp(self):
        self.dish = dict(name="Салат", description="", ingredients=["Огурец"],
                         tags=["Без_рыбы", "без молока"])

    def test_each_allergy_needs_confirmation(self):
        request = menu.RecommendationRequest(allergies=[" РЫБА ", "Молоко"])
        self.assertTrue(menu.eligible(self.dish, request))
        self.dish["tags"].remove("без молока")
        self.assertFalse(menu.eligible(self.dish, request))

    def test_conflict_overrides_confirmation(self):
        request = menu.RecommendationRequest(allergies=["рыба"])
        for field, value in (("name", "Сёмга"), ("description", "с тунцом"),
                             ("ingredients", ["Форель"])):
            with self.subTest(field=field):
                self.assertFalse(menu.eligible({**self.dish, field: value}, request))

    def test_missing_ingredients(self):
        self.dish["ingredients"] = []
        self.assertFalse(menu.eligible(self.dish, menu.RecommendationRequest(allergies=["рыба"])))

    def test_unknown_allergy(self):
        self.assertFalse(menu.eligible(self.dish, menu.RecommendationRequest(allergies=["киви"])))

    def test_custom_allergy_uses_verified_tags_without_ingredients(self):
        safe = dict(self.dish, ingredients=[], tags=["без курица"])
        unsafe = dict(self.dish, ingredients=[], tags=["без курица", "с курица"])
        request = menu.RecommendationRequest(allergies=["Курица"])
        self.assertTrue(menu.eligible(safe, request))
        self.assertFalse(menu.eligible(unsafe, request))

    def test_custom_allergy_names_use_safety_and_conflict_tags(self):
        request = menu.RecommendationRequest(allergies=["Мясо птицы"])
        self.assertTrue(menu.eligible(
            dict(self.dish, ingredients=[], tags=["без мясо птицы"]), request
        ))
        self.assertFalse(menu.eligible(
            dict(self.dish, ingredients=[], tags=["с мясо птицы"]), request
        ))


class RankingTests(unittest.TestCase):
    def rank(self, prices, budget=None):
        dishes = {i: dict(id=i, name=f"Блюдо {i}", price=price, description="", tags=[])
                  for i, price in enumerate(prices, 1)}
        ranks = [{"id": i, "score": 1 / i} for i in reversed(dishes)]
        with patch.object(menu, "candidates", return_value=dishes), patch.object(
            menu.client, "complete", return_value=json.dumps({"items": ranks})
        ):
            result = menu.recommend(menu.RecommendationRequest(budget=budget))
        return [item.id for item in result.items]

    def test_all_ranked_dishes_are_returned_for_recommendations(self):
        self.assertEqual(self.rank([100] * 7), [1, 2, 3, 4, 5, 6, 7])

    def test_budget_is_applied_to_each_dish(self):
        self.assertEqual(self.rank([99.9, 50, 0.1], budget=100), [1, 2, 3])


class GigaChatTests(unittest.TestCase):
    def setUp(self):
        self.client = GigaChatClient()
        self.client.credentials = "test-key"

    @patch("gigachat_client.requests.post")
    def test_refresh_one_minute_before_expiry(self, post):
        post.side_effect = [
            Mock(status_code=200, json=Mock(return_value={"access_token": token, "expires_at": expiry}))
            for token, expiry in [("first", 200000), ("second", 300000)]
        ]
        with patch("gigachat_client.time") as clock:
            clock.time.return_value = 139
            self.assertEqual(self.client._access_token(), "first")
            self.assertEqual(self.client._access_token(), "first")
            clock.time.return_value = 140
            self.assertEqual(self.client._access_token(), "second")
        self.assertEqual(post.call_count, 2)

    @patch("gigachat_client.requests.post")
    def test_incomplete_answer_is_rejected(self, post):
        choice = {"finish_reason": "length", "message": {"content": "partial"}}
        post.return_value.status_code = 200
        post.return_value.json.return_value = {"choices": [choice]}
        with patch.object(self.client, "_access_token", return_value="token"):
            with self.assertRaises(HTTPException) as error:
                self.client.complete([])
        self.assertEqual(error.exception.status_code, 502)


if __name__ == "__main__":
    unittest.main(verbosity=2)
