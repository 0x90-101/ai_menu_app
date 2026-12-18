"""Server-only GigaChat transport. No network calls during import."""

import logging
import os
import time
import uuid
from threading import Lock

import requests
from fastapi import HTTPException

OAUTH = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT = "https://api.giga.chat/v1/chat/completions"
logger = logging.getLogger(__name__)


class GigaChatClient:
    def __init__(self):
        self.credentials = os.getenv("GIGACHAT_CREDENTIALS", "").strip()
        self.scope = os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS"
        self.model = os.getenv("GIGACHAT_MODEL") or "GigaChat"
        ca_bundle = os.getenv("GIGACHAT_CA_BUNDLE", "").strip()
        self.verify = False if ca_bundle.casefold() in {"0", "false", "no"} else (ca_bundle or True)
        self._lock = Lock()
        self._token = None
        self._expires = 0

    def _post(self, url, **kwargs):
        try:
            return requests.post(
                url,
                verify=self.verify,
                timeout=(4, 8 if url == OAUTH else 25),
                allow_redirects=False,
                **kwargs,
            )
        except requests.Timeout:
            raise HTTPException(504, "GigaChat не ответил вовремя") from None
        except requests.RequestException as exc:
            logger.warning("GigaChat connection error: %s", type(exc).__name__)
            raise HTTPException(503, "Соединение с GigaChat недоступно") from None

    @staticmethod
    def _payload(response):
        if response.status_code != 200:
            logger.warning("GigaChat HTTP %d", response.status_code)
            raise HTTPException(503, "GigaChat временно недоступен")
        try:
            return response.json()
        except (ValueError, TypeError):
            raise HTTPException(502, "Некорректный ответ GigaChat") from None

    def _access_token(self, rejected=None):
        if not self.credentials:
            raise HTTPException(503, "GigaChat не настроен на сервере")
        with self._lock:
            if self._token and self._token != rejected and time.time() < self._expires:
                return self._token
            data = self._payload(
                self._post(
                    OAUTH,
                    data={"scope": self.scope},
                    headers={
                        "Authorization": f"Basic {self.credentials}",
                        "RqUID": str(uuid.uuid4()),
                    },
                )
            )
            token = data["access_token"]
            if not isinstance(token, str) or not token.strip():
                raise ValueError("Invalid OAuth token")
            # OAuth returns a Unix timestamp in milliseconds.
            self._expires = int(data["expires_at"]) / 1000 - 60
            self._token = token
            return token

    def complete(self, messages):
        payload = {"model": self.model, "messages": messages, "temperature": 0.1}
        try:
            token = self._access_token()
            for attempt in range(2):
                response = self._post(
                    CHAT, json=payload, headers={"Authorization": f"Bearer {token}"}
                )
                if response.status_code != 401 or attempt:
                    break
                token = self._access_token(rejected=token)
            choice = self._payload(response)["choices"][0]
            if choice.get("finish_reason", "stop") != "stop":
                raise ValueError("Incomplete response")
            content = choice["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("Missing content")
            return content
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            AttributeError,
            OverflowError,
        ):
            raise HTTPException(502, "Некорректный ответ GigaChat") from None
