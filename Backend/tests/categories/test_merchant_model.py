"""What is asked to Claude, and what is made of its answer. Nothing leaves the test."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from app.categories.merchant_model import (
    BATCH_SIZE,
    MODEL,
    Answer,
    MerchantModel,
    ModelUnavailableError,
    Question,
    build_merchant_model,
)
from app.categories.seed import DEFAULT_CATEGORIES
from app.config import settings

KEY = "clave-inventada"
QUESTIONS = [
    Question("KIOSK INVENTADO", "card"),
    Question("SEGUROS INVENTADOS", "direct_debit"),
]


def message(answers: object, *, stop_reason: str = "end_turn") -> dict[str, Any]:
    """An answer of the API. The model thinks first, and that is another block."""
    text = answers if isinstance(answers, str) else json.dumps({"comercios": answers})
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": MODEL,
        "content": [
            {"type": "thinking", "thinking": "", "signature": "x"},
            {"type": "text", "text": text},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }


def answer(i: object, c: object = "B", p: object = 90, marca: object = "Kiosk") -> dict:
    return {"i": i, "c": c, "p": p, "marca": marca}


def model_that(
    reply: Callable[[httpx2.Request], httpx2.Response],
) -> MerchantModel:
    return MerchantModel(KEY, transport=httpx2.MockTransport(reply), max_retries=0)


async def ask(body: dict[str, Any]) -> list[Answer | None]:
    model = model_that(lambda _: httpx2.Response(200, json=body))
    try:
        return await model.ask(QUESTIONS)
    finally:
        await model.close()


async def test_only_the_name_and_the_kind_of_payment_are_sent() -> None:
    sent: list[httpx2.Request] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        return httpx2.Response(200, json=message([answer(1), answer(2, "N")]))

    model = model_that(reply)
    await model.ask(QUESTIONS)
    await model.close()

    [request] = sent
    body = json.loads(request.content)
    assert KEY not in str(request.url)
    assert KEY not in request.content.decode()
    assert body["model"] == MODEL
    assert body["output_config"]["effort"] == "low"
    # The model rejects these parameters, and thinks unless it is told not to.
    assert not body.keys() & {"temperature", "top_p", "top_k", "thinking", "metadata"}
    [turn] = body["messages"]
    assert json.loads(turn["content"]) == [
        {"i": 1, "comercio": "Kiosk Inventado", "pago": "tarjeta"},
        {"i": 2, "comercio": "Seguros Inventados", "pago": "recibo"},
    ]


async def test_it_chooses_among_the_categories_of_wallo_only() -> None:
    sent: list[dict[str, Any]] = []

    def reply(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return httpx2.Response(200, json=message([]))

    model = model_that(reply)
    await model.ask(QUESTIONS)
    await model.close()

    offered = [
        line.split(") ")[1].split(":")[0]
        for line in sent[0]["system"].splitlines()
        if line[1:3] == ") "
    ]
    expenses = {
        category["name"]
        for category in DEFAULT_CATEGORIES
        if category["type"] == "expense"
    }
    # What the name of a shop never tells. It can also be none of the others.
    assert expenses - set(offered) == {
        "Comisiones bancarias",
        "Efectivo retirado",
        "Otros gastos",
        "Pagos a personas",
        "Regalos",
    }
    assert set(offered) - expenses == {"Ninguna"}
    assert len(offered) == len(set(offered))
    schema = sent[0]["output_config"]["format"]["schema"]
    letters = schema["properties"]["comercios"]["items"]["properties"]["c"]["enum"]
    assert "".join(letters) == "ABCDEFGHIJKLMNOPQ"


async def test_answers_are_matched_by_number() -> None:
    assert await ask(
        message([answer(2, "N", 100, "Seguros"), answer(1, "B", 64, " Kiosk Ñu ")])
    ) == [
        Answer("Restaurantes y Bares", 0.64, "KIOSK NU"),
        Answer("Seguros", 1.0, "SEGUROS"),
    ]


async def test_not_knowing_is_also_an_answer() -> None:
    assert await ask(message([answer(1, "Q", 30), answer(2, "N", 95, "")])) == [
        Answer(None, 0.0, "KIOSK"),
        Answer("Seguros", 0.95, None),
    ]


@pytest.mark.parametrize(
    "wrong",
    [
        answer(1, p=101),
        answer(1, p=-1),
        answer(1, p="90"),
        answer(1, p=True),
        answer(1, c="Z"),
        answer(1, c="Restaurantes y Bares"),
        answer(1, c=None),
        answer(0),
        answer(3),
        answer("1"),
        answer(None),
        answer(1.0),
        answer(1.5),
        answer(True),
        {"i": 1},
        "B",
        None,
    ],
)
async def test_a_wrong_answer_counts_only_as_missing(wrong: object) -> None:
    assert await ask(message([wrong, answer(2, "N", 95)])) == [
        None,
        Answer("Seguros", 0.95, "KIOSK"),
    ]


@pytest.mark.parametrize("brand", ["x" * 81, "ERR\u0000", "Zunexa\nOtra", 7, None])
async def test_what_cannot_be_a_brand(brand: object) -> None:
    first, _ = await ask(message([answer(1, marca=brand)]))
    assert first == Answer("Restaurantes y Bares", 0.9, None)


@pytest.mark.parametrize("other", [answer(1, "C"), answer(1), answer(1, p=104)])
async def test_two_answers_for_the_same_shop_are_none(other: object) -> None:
    assert await ask(message([other, answer(1, "B"), answer(2, "N")])) == [
        None,
        Answer("Seguros", 0.9, "KIOSK"),
    ]


@pytest.mark.parametrize(
    "body",
    [
        message([answer(1), answer(2)], stop_reason="max_tokens"),
        message([answer(1), answer(2)], stop_reason="refusal"),
        message([answer(1), answer(2)], stop_reason="schema_enforcement_failed"),
        message("no es JSON"),
        message("[]"),
        message('{"otra": 1}'),
        message('{"comercios": 1}'),
        message([]) | {"content": []},
    ],
)
async def test_an_unusable_answer_says_nothing(body: dict[str, Any]) -> None:
    assert await ask(body) == [None, None]


@pytest.mark.parametrize(
    "content", [b'{"id":', b"", b"[]", b"null", b'{"content": 1}', b"\xff"]
)
async def test_an_answer_that_arrives_cut_says_nothing(content: bytes) -> None:
    headers = {"content-type": "application/json"}
    model = model_that(lambda _: httpx2.Response(200, content=content, headers=headers))
    assert await model.ask(QUESTIONS) == [None, None]
    await model.close()


@pytest.mark.parametrize(
    ("reason", "logged"), [("refusal", "refusal"), ("KIOSK INVENTADO", "format")]
)
async def test_the_log_has_only_known_reasons(
    caplog: pytest.LogCaptureFixture, reason: str, logged: str
) -> None:
    await ask(message([answer(1)], stop_reason=reason))
    [record] = [each for each in caplog.records if each.name.startswith("app.")]
    assert record.getMessage() == f"merchant_model_no_answer reason={logged}"


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404, 429, 500, 529])
async def test_a_service_that_does_not_answer(status: int) -> None:
    error = {"type": "error", "error": {"type": "x", "message": f"{KEY} KIOSK"}}
    model = model_that(lambda _: httpx2.Response(status, json=error))
    with pytest.raises(ModelUnavailableError) as raised:
        await model.ask(QUESTIONS)
    await model.close()
    # Nothing of what was sent or answered reaches the log.
    assert str(raised.value) == f"HTTP_{status}"
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__


async def test_a_service_out_of_reach() -> None:
    def reply(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("KIOSK", request=request)

    model = model_that(reply)
    with pytest.raises(ModelUnavailableError, match="APIConnectionError"):
        await model.ask(QUESTIONS)
    await model.close()


async def test_it_does_not_ask_for_too_many() -> None:
    model = model_that(lambda _: httpx2.Response(500))
    with pytest.raises(ValueError, match="at most"):
        await model.ask(QUESTIONS * BATCH_SIZE)
    await model.close()


async def test_without_a_key_there_is_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    # The key of whoever starts the server is for other things.
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    monkeypatch.setattr(settings, "merchant_model_api_key", "")
    assert build_merchant_model() is None

    monkeypatch.setattr(settings, "merchant_model_api_key", KEY)
    model = build_merchant_model()
    assert model is not None
    await model.close()
