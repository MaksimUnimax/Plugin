"""Conversational replies and optional guest analytics categories."""

import json
import re

FIELDS=("marketplace","need","objection","workstyle","readiness")
STEPS=("none","description","registration","connection","support","payment","clarify")

INTERESTS = frozenset({
    "sales_analysis", "finance", "advertising", "catalog", "files", "connection", "delegation",
})
OBJECTIONS = frozenset({
    "price", "registration", "privacy", "compatibility", "trust", "complexity",
})

GUEST_QUALIFICATION = (
    "\nОтвечай естественно. "
    "Оценивай интерес и возражение отдельно. Категория описывает слова продавца в последней реплике, "
    "поэтому не переноси метки из истории и не выводи их из тем своего ответа. "
    "Интерес — конкретная работа, которую продавец хочет выполнить, или прямо заявленная потребность. "
    "Если он явно повторяет эту потребность в уточнении, отметь её снова для этой реплики. "
    "Общий вопрос о возможностях, условиях или тарифе сам по себе не выражает предметный интерес. "
    "Возражение — явный отказ или препятствие, о котором сказал продавец. "
    "При отказе с общим вопросом поставь метку возражения и оставь интерес null. "
    "Обе метки допустимы, когда продавец отдельно назвал конкретную задачу и препятствие. "
    "interest: sales_analysis (продажи), finance (деньги), advertising (реклама), catalog (карточки), "
    "files (файлы), connection (подключение), delegation (делегирование). "
    "objection: price (не устраивает цена), registration (отказ регистрироваться), "
    "privacy (опасение за данные), compatibility (препятствие по тарифу или устройству), "
    "trust (недоверие результату), complexity (сложность). "
    "Вопрос о цене сам по себе не является возражением. Для неопределённой категории оставь null. "
    "Не добавляй контакты, идентификаторы и другие поля. "
    "При явной просьбе подготовить действие соблюдай отдельный формат действия без меток."
)


GUEST_TEXT_OUTPUT = (
    " Если обе категории неясны, ответь обычным текстом. "
    'При ясной категории верни объект {"reply":"<ответ>","interest":null,"objection":null}, заменив нужное null.'
)


GUEST_JSON_OUTPUT = (
    "\nФормат консультации — один JSON-объект без Markdown. Сначала заполни метки и их основания "
    "по последней реплике продавца, затем напиши ответ в обязательное строковое поле reply. "
    "Поля объекта консультации: reply, interest, objection, interestEvidence, objectionEvidence. "
    "Для каждой метки с категорией укажи отдельную точную цитату из последней реплики. Цитата для "
    "интереса должна сама назвать предмет и задачу, даже без истории и без твоего ответа. "
    "Обзорный вопрос о том, что можно сделать с документами, не называет задачу или показатель. "
    "Не выбирай предметную метку, когда пример задачи появился только в твоём ответе или истории. "
    "Если основания для метки нет, оставь категорию и её цитату null. "
    'Пример без предметного интереса: {"interest":null,"interestEvidence":null,'
    '"objection":"registration","objectionEvidence":"Я пока не хочу заводить аккаунт",'
    '"reply":"Можно сначала обсудить варианты."}. '
    'Пример явного интереса: {"interest":"sales_analysis",'
    '"interestEvidence":"Хочу сравнить число выкупов за месяц","objection":null,'
    '"objectionEvidence":null,"reply":"Возьмите два полных периода."}. '
    "При явной просьбе подготовить действие верни только объект действия из отдельного списка."
)



# An explicit statement can establish a category independently of model metadata.
# Match a complete affirmative clause, without importing the prior topic.
EXPLICIT_SALES_ANALYSIS = re.compile(
    r"^\s*(?:да,\s*)?(?:меня интересует|мне нужен|хочу)\s+"
    r"(?:именно\s+)?анализ\s+продаж"
    r"(?:\s+(?:на\s+)?(?:ozon|озон(?:е)?|wb|wildberries))?"
    r"\s*(?:[.!](?![.!?])|$)",
    re.IGNORECASE,
)

EXPLICIT_REGISTRATION_OBJECTION = re.compile(
    r"^\s*(?:нет,\s*)?(?:я\s+)?"
    r"(?:регистрироваться\s+(?:(?:точно|пока|сейчас)\s+){0,3}не\s+(?:буду|хочу|готова?)"
    r"|(?:(?:точно|пока|сейчас)\s+){0,3}не\s+(?:буду|хочу|готова?)\s+регистрироваться)"
    r"\s*(?:[.!](?![.!?])|$)",
    re.IGNORECASE,
)

GENERAL_REPORT_QUESTION = re.compile(
    r"\s*(?:что (?:я\s+)?(?:могу|можно)\s+(?:сравнить|посчитать|проверить)"
    r"|можно сначала понять,\s+что получится)"
    r"\s+(?:в|по|на|из)\s+(?:(?:своих|собственных|моих|готовых)\s+)?"
    r"(?:отч[её]тах|отч[её]там|отч[её]тов|выгрузках|выгрузкам|выгрузок|файлах|файлам|файлов)"
    r"(?:\s+без подключения(?: магазина)?)?\s*\??\s*",
    re.IGNORECASE,
)



MEMBER_JSON_OUTPUT = (
    "\nВерни один JSON-объект. Для ответа на вопрос используй только поле reply с текстом. "
    "Для запроса действия используй только предусмотренный объект action. "
    "Просьба переключить язык кабинета на казахский означает "
    '{"action":"set_language","language":"kk"}, а на русский — '
    '{"action":"set_language","language":"ru"}. '
    "Кнопку подтверждения и текст предложения создаёт сервер из объекта действия."
)


def conversational_text(text):
    if not isinstance(text,str) or not text.strip() or len(text.encode())>16000:
        raise ValueError("invalid_answer_text")
    result=text.strip()
    # Do not publish a service object as a chat message. No parsing of
    # auxiliary metadata is required to accept ordinary language.
    if result.startswith(("{","\x60\x60\x60")):
        raise ValueError("invalid_answer_text")
    return result

class GuestReplyError(ValueError):
    """A stable status code plus a diagnostic reason that contains no reply data."""

    def __init__(self, code, *, reason=None):
        super().__init__(code)
        self.reason = reason or code


def guest_reply_envelope(text, *, question=None):
    try:
        value = json.loads(text)
    except ValueError:
        raise GuestReplyError("invalid_guest_json") from None
    if not isinstance(value, dict):
        raise GuestReplyError("invalid_guest_envelope", reason="not_object")
    if "action" in value:
        if "reply" in value:
            raise GuestReplyError("invalid_guest_envelope", reason="mixed_reply_and_action")
        return None
    if "reply" not in value:
        raise GuestReplyError("invalid_guest_envelope", reason="missing_reply")
    # A structured reply has only one displayed field. Unknown metadata never
    # reaches the transcript, the labels or the action dispatcher.
    fields = {"reply", "interest", "objection", "interestEvidence", "objectionEvidence"}
    if question is None and value.keys() - fields:
        raise GuestReplyError("invalid_guest_envelope", reason="unexpected_fields")
    try:
        answer = conversational_text(value["reply"])
    except ValueError:
        raise GuestReplyError("invalid_guest_reply") from None
    labels = {}
    for field, allowed in (("interest", INTERESTS), ("objection", OBJECTIONS)):
        category = value.get(field)
        if not isinstance(category, str) or category not in allowed:
            continue
        # Quoted evidence stays transient. Missing or unmatched evidence suppresses
        # the label without discarding the customer's reply.
        if question is not None:
            evidence = value.get(field + "Evidence")
            if not isinstance(evidence, str) or not evidence.strip() or evidence.strip() not in question:
                continue
        labels[field] = category
    if question is not None:
        if EXPLICIT_SALES_ANALYSIS.match(question):
            labels["interest"] = "sales_analysis"
        refusal = EXPLICIT_REGISTRATION_OBJECTION.match(question)
        if refusal:
            labels["objection"] = "registration"
            # A general question about available reports leaves the task unspecified.
            if GENERAL_REPORT_QUESTION.fullmatch(question[refusal.end():]):
                labels.pop("interest", None)
    return answer, labels


def member_reply_envelope(text):
    """Decode an advisory reply, or leave an action for the existing dispatcher."""
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("invalid_member_envelope")
    if "action" in value:
        if "reply" in value:
            raise ValueError("mixed_reply_and_action")
        return None
    if value.keys() != {"reply"}:
        raise ValueError("invalid_member_envelope")
    return conversational_text(value["reply"])
