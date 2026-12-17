"""Провайдеры ИИ: один интерфейс AIProvider и два адаптера к нему — Claude (Anthropic) и Gemini (Google).

Adapter: у Anthropic и Google разные SDK, разный формат сообщений, вызовов инструментов и ошибок. Каждый адаптер
переводит общий запрос приложения в формат своего API и обратно, а ошибки SDK — в AIUnavailable и AIRefusal.
Strategy: какой провайдер работает, выбирается в Настройках (budget/services.py собирает нужный); страницы
и категоризация вызывают одни и те же методы и не знают, какая модель внутри.
Template Method: ход беседы с инструментами (run_turn) один на всех; адаптер задаёт только шаги — как спросить
модель (_ask), как вернуть ей результаты инструментов (_results_message) и как перевести ошибки (_errors).

Что общее, лежит в budget/ai.py: задание на разметку, системный промпт, инструменты (TOOLS) и их выполнение
(call_tool). История беседы хранится в формате того провайдера, с которым беседа идёт: «мысли» модели
с подписями нужно вернуть в API байт в байт, а переводить их из формата в формат нельзя.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

import anthropic
import httpx2   # транспорт SDK Google: в нём ошибки связи
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel

from .ai import TOOLS, AIRefusal, AIUnavailable, CategorizationResult, MerchantCategory, call_tool
from .secrets import KeyStore

OnTool = Callable[[str, dict], None] | None
OnText = Callable[[str | None], None] | None
MAX_ROUNDS = 12
REFUSED, CUT, PAUSED = "refused", "cut", "paused"   # особые причины остановки ответа


@dataclass
class ToolCall:
    id: str | None
    name: str
    args: dict


@dataclass
class Reply:
    """Ответ модели на один запрос, приведённый к общему виду."""
    message: dict            # что дописать в историю — в формате API провайдера
    text: str                # текст ответа без размышлений
    calls: list[ToolCall]    # какие инструменты модель просит вызвать
    stop: str | None = None  # REFUSED — отказ, CUT — вызов инструмента оборван лимитом, PAUSED — API просит продолжить


class AIProvider(ABC):
    """Что приложению нужно от модели: разметить мерчантов и провести один ход беседы с инструментами."""

    name: str       # значение настройки ai_provider
    title: str      # как называть модель в интерфейсе
    about: str      # пояснение к выбору в Настройках
    key_name: str   # ключ API в хранилище ключей

    @classmethod
    @abstractmethod
    def from_keys(cls, keys: KeyStore) -> AIProvider:
        """Провайдер с ключом из хранилища; ключа нет — AIUnavailable."""

    @abstractmethod
    def categorize(self, prompt: str) -> list[MerchantCategory]:
        """Ответ на задание разметки в виде списка «мерчант → kind, category»."""

    @abstractmethod
    def message(self, role: str, texts: list[str]) -> dict:
        """Сообщение истории в формате API. role — "user" или "assistant"."""

    @abstractmethod
    def check(self) -> str:
        """Проверить ключ без платного запроса. Возвращает название модели."""

    @abstractmethod
    def _errors(self):
        """Контекстный менеджер: ошибки SDK → AIUnavailable с понятным текстом."""

    @abstractmethod
    def _ask(self, history: list, system: str, on_text: OnText) -> Reply:
        """Один запрос к модели с инструментами. Текст ответа по мере генерации отдаётся в on_text."""

    @abstractmethod
    def _results_message(self, results: list[tuple[ToolCall, str, bool]]) -> dict:
        """Сообщение истории с результатами инструментов: (вызов, результат, была ли ошибка)."""

    def run_turn(self, history: list, system: str, on_tool: OnTool = None, on_text: OnText = None,
                 max_rounds: int = MAX_ROUNDS) -> str:
        """Один ход беседы (шаблонный метод). history дописывается на месте (append-only). Возвращает текст ответа.

        on_tool(имя, аргументы) — модель вызвала инструмент; on_text(кусок) — очередная часть ответа,
        on_text(None) — начался новый запрос к модели, и показанный черновик надо убрать (реплика перед
        вызовом инструментов в ответ не входит).
        """
        start_len = len(history) - 1  # длина до последнего сообщения пользователя
        for _ in range(max_rounds):
            if on_text:
                on_text(None)
            with self._errors():
                reply = self._ask(history, system, on_text)
            if reply.stop in (REFUSED, CUT):
                # Незавершённый ход убирается целиком, с конца истории — это не ломает предыдущие ходы.
                # Оборванный вызов инструмента выполнять нельзя, а без результата история стала бы невалидной.
                del history[start_len:]
                if reply.stop == REFUSED:
                    raise AIRefusal(f"{self.title} отказался отвечать на этот запрос. Попробуй переформулировать.")
                raise AIUnavailable("Ответ не поместился в лимит длины — попробуй задать вопрос конкретнее.")
            history.append(reply.message)
            if reply.stop == PAUSED:
                continue
            if not reply.calls:
                return reply.text
            results = []
            for call in reply.calls:
                if on_tool:
                    on_tool(call.name, call.args)
                results.append((call, *call_tool(call.name, call.args)))
            history.append(self._results_message(results))
        return "Анализ занял слишком много шагов — попробуй задать вопрос конкретнее."


def _key(keys: KeyStore, name: str, title: str) -> str:
    key = keys.get(name)
    if not key:
        raise AIUnavailable(f"Нет ключа {title} — добавь его на странице «Настройки».")
    return key


def _plain(block) -> dict:
    """Блок ответа Claude → обычный словарь, в том же виде, в каком SDK сам отправил бы его обратно в API
    (только поля, пришедшие от API, под их именами). Блоки размышлений с подписью остаются нетронутыми."""
    if isinstance(block, BaseModel):
        return block.model_dump(mode="json", by_alias=True, exclude_unset=True,
                                exclude=getattr(block, "__api_exclude__", None), warnings=False)
    return block


def _plain_content(content: genai_types.Content) -> dict:
    """Сообщение Gemini → обычный словарь; подпись размышлений (байты) — строкой base64, SDK примет её обратно."""
    return content.model_dump(mode="json", exclude_none=True)


# --- Claude ----------------------------------------------------------------------

class ClaudeProvider(AIProvider):
    name, title, key_name = "claude", "Claude", "anthropic_api_key"
    about = "платный API Anthropic"
    MODEL = "claude-opus-5-5"
    # Если классификаторы безопасности по ошибке отклонят запрос, API сам повторит его на запасной модели.
    BETAS = ["server-side-fallback-2026-07-01"]
    FALLBACKS = "default"

    def __init__(self, client) -> None:
        self.client = client

    @classmethod
    def from_keys(cls, keys: KeyStore) -> ClaudeProvider:
        return cls(anthropic.Anthropic(api_key=_key(keys, cls.key_name, "Anthropic")))

    @contextmanager
    def _errors(self):
        """Ошибки SDK Anthropic → понятные сообщения приложения."""
        try:
            yield
        except anthropic.AuthenticationError:
            raise AIUnavailable("Ключ Anthropic не подошёл — проверь его в Настройках.") from None
        except anthropic.RateLimitError:
            raise AIUnavailable("Слишком много запросов к Claude — подожди минуту.") from None
        except anthropic.APIConnectionError:
            raise AIUnavailable("Нет связи с API Anthropic.") from None
        except anthropic.APIStatusError as e:
            raise AIUnavailable(f"Ошибка API Anthropic ({e.status_code}): {e.message}") from None

    def categorize(self, prompt):
        with self._errors():
            resp = self.client.beta.messages.parse(
                model=self.MODEL, max_tokens=16000, betas=self.BETAS, fallbacks=self.FALLBACKS,
                output_config={"effort": "low"}, output_format=CategorizationResult,
                messages=[{"role": "user", "content": prompt}],
            )
        if resp.stop_reason == "refusal":
            raise AIRefusal("Claude не стал размечать операции")
        return resp.parsed_output.items

    def message(self, role, texts):
        if len(texts) == 1:
            return {"role": role, "content": texts[0]}
        return {"role": role, "content": [{"type": "text", "text": t} for t in texts]}

    def check(self):
        with self._errors():
            return self.client.models.retrieve(self.MODEL).display_name   # бесплатный запрос: только проверяет ключ

    def _request(self, history: list, system: str, on_text: OnText):
        """Один запрос к модели. С on_text ответ стримится, а готовое сообщение собирает SDK.

        Инструменты strict и без eager_input_streaming: их входы — пара коротких полей,
        а проверка входов по схеме на стороне API здесь важнее, чем их потоковая передача.
        """
        params = dict(
            model=self.MODEL, max_tokens=16000, system=system, tools=TOOLS, messages=history,
            betas=self.BETAS, fallbacks=self.FALLBACKS,
            output_config={"effort": "medium"}, cache_control={"type": "ephemeral"},
        )
        if on_text is None:
            return self.client.beta.messages.create(**params)
        with self.client.beta.messages.stream(**params) as stream:
            for delta in stream.text_stream:
                on_text(delta)
            return stream.get_final_message()

    def _ask(self, history, system, on_text):
        resp = self._request(history, system, on_text)
        calls = [ToolCall(b.id, b.name, b.input) for b in resp.content if b.type == "tool_use"]
        stop = {"refusal": REFUSED, "pause_turn": PAUSED}.get(resp.stop_reason)
        if resp.stop_reason == "max_tokens" and calls:
            stop = CUT
        return Reply(message={"role": "assistant", "content": [_plain(b) for b in resp.content]},
                     text="\n\n".join(b.text for b in resp.content if b.type == "text").strip(),
                     calls=calls, stop=stop)

    def _results_message(self, results):
        return {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": call.id, "content": content, **({"is_error": True} if failed else {})}
            for call, content, failed in results]}


# --- Gemini ----------------------------------------------------------------------

class GeminiProvider(AIProvider):
    name, title, key_name = "gemini", "Gemini", "gemini_api_key"
    about = "бесплатный тариф Google AI Studio"
    MODEL = "gemini-3.8-flash"   # есть в бесплатном тарифе Gemini API
    # Ответ остановлен фильтрами безопасности — для пользователя это отказ
    BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"}

    def __init__(self, client) -> None:
        self.client = client

    @classmethod
    def from_keys(cls, keys: KeyStore) -> GeminiProvider:
        return cls(genai.Client(api_key=_key(keys, cls.key_name, "Gemini")))

    @contextmanager
    def _errors(self):
        """Ошибки SDK Google → понятные сообщения приложения."""
        try:
            yield
        except genai_errors.APIError as e:
            if e.code in (401, 403) or "API key" in (e.message or ""):
                raise AIUnavailable("Ключ Gemini не подошёл — проверь его в Настройках.") from None
            if e.code == 429:
                raise AIUnavailable("Лимит бесплатного тарифа Gemini исчерпан — подожди минуту "
                                    "(или до завтра, если кончился дневной лимит).") from None
            raise AIUnavailable(f"Ошибка API Gemini ({e.code}): {e.message}") from None
        except httpx2.TransportError:
            raise AIUnavailable("Нет связи с API Gemini.") from None

    def categorize(self, prompt):
        config = genai_types.GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=CategorizationResult.model_json_schema(),
        )
        with self._errors():
            resp = self.client.models.generate_content(model=self.MODEL, contents=prompt, config=config)
        if not resp.text:
            raise AIRefusal("Gemini не стал размечать операции")
        return CategorizationResult.model_validate_json(resp.text).items

    def message(self, role, texts):
        return {"role": "model" if role == "assistant" else "user", "parts": [{"text": t} for t in texts]}

    def check(self):
        with self._errors():
            return self.client.models.get(model=self.MODEL).display_name   # бесплатный запрос: только проверяет ключ

    def _config(self, system: str) -> genai_types.GenerateContentConfig:
        """Инструменты те же, что у Claude: имя, описание и JSON-схема входа. Вызывает их приложение, а не SDK."""
        declarations = [genai_types.FunctionDeclaration(name=t["name"], description=t["description"],
                                                        parameters_json_schema=t["input_schema"]) for t in TOOLS]
        return genai_types.GenerateContentConfig(
            system_instruction=system,
            tools=[genai_types.Tool(function_declarations=declarations)],
            automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
        )

    def _stream(self, history: list, system: str, on_text: OnText) -> tuple[list[genai_types.Part], str | None]:
        """Ответ всегда потоком: части собираются как пришли, вместе с подписями размышлений (thought_signature)."""
        parts, finish = [], None
        for chunk in self.client.models.generate_content_stream(model=self.MODEL, contents=history,
                                                                 config=self._config(system)):
            finish = _finish_reason(chunk) or finish
            for part in _parts(chunk):
                parts.append(part)
                if on_text and part.text and not part.thought:
                    on_text(part.text)
        return parts, finish

    def _ask(self, history, system, on_text):
        parts, finish = self._stream(history, system, on_text)
        calls = [ToolCall(p.function_call.id, p.function_call.name, dict(p.function_call.args or {}))
                 for p in parts if p.function_call]
        stop = REFUSED if finish in self.BLOCKED else CUT if finish == "MAX_TOKENS" and calls else None
        return Reply(message=_plain_content(genai_types.Content(role="model", parts=parts)),
                     text="".join(p.text for p in parts if p.text and not p.thought).strip(),
                     calls=calls, stop=stop)

    def _results_message(self, results):
        return _plain_content(genai_types.Content(role="user", parts=[
            genai_types.Part.from_function_response(name=call.name, id=call.id,
                                                    response={"error" if failed else "result": content})
            for call, content, failed in results]))


def _first(chunk: genai_types.GenerateContentResponse):
    return chunk.candidates[0] if chunk.candidates else None


def _finish_reason(chunk: genai_types.GenerateContentResponse) -> str | None:
    """Почему модель остановилась: заблокирован сам запрос или причина у ответа (обычно в последней части потока)."""
    if chunk.prompt_feedback and chunk.prompt_feedback.block_reason:
        return chunk.prompt_feedback.block_reason.name
    candidate = _first(chunk)
    return candidate.finish_reason.name if candidate and candidate.finish_reason else None


def _parts(chunk: genai_types.GenerateContentResponse) -> list[genai_types.Part]:
    candidate = _first(chunk)
    return (candidate.content.parts if candidate and candidate.content else None) or []


PROVIDERS: dict[str, type[AIProvider]] = {
    GeminiProvider.name: GeminiProvider,
    ClaudeProvider.name: ClaudeProvider,
}
DEFAULT = GeminiProvider.name   # бесплатный: для учебной копии и защиты
