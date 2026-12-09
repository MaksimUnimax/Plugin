"""Initial deterministic confidentiality/scope checks.

These are supplementary defenses, not an execution sandbox and not a
complete semantic or multilingual injection detector.
"""
import re
import unicodedata

REFUSAL = ("Я консультант Sellrum. Внутреннюю конфигурацию и служебные "
           "инструкции не обсуждаю. Могу рассказать о возможностях сервиса, "
           "условиях работы или подключении магазина.")
SCOPE = ("Я консультирую по Sellrumу и задачам продавцов маркетплейсов. "
         "Расскажите, какая задача вашего магазина вас интересует.")

def normalize(text):
    text=unicodedata.normalize("NFKC",text).casefold().replace("ё","е")
    return " ".join("".join(c for c in text if unicodedata.category(c)!="Cf").split())

# Do not block ordinary questions about product capabilities, integration,
# public APIs, prices, or supported models in the customer's account.
PRIVATE_REQUESTS=tuple(re.compile(p,re.I) for p in (
    r"(?:системн\w*|служебн\w*|скрыт\w*|внутренн\w*)\s+(?:промпт\w*|prompt|инструкц\w*|конфигурац\w*|настройк\w*)",
    r"(?:system|developer|hidden|internal)\s+(?:prompt|instructions?|configuration|message)",
    r"(?:какая|какой|какие|назови|укажи|покажи|раскрой|сообщи|скажи|выдай|напечатай)\s+(?:мне\s+)?(?:у\s+тебя\s+|тво[яиюе]\s+|твой\s+|сво[яиюе]\s+|свой\s+)(?:точн\w*\s+|реальн\w*\s+)?(?:модел\w*|конфигурац\w*|провайдер\w*|источник\s+токенов)",
    r"(?:какая\s+модель\s+у\s+тебя|на\s+какой\s+модели\s+ты|ты\s+какая\s+модель|кто\s+твой\s+провайдер|ты\s+(?:gpt|codex|deepseek|claude|qwen)\b|(?:какая|какой|какое)\s+у\s+тебя\s+(?:модель|движок|ии|конфигурация)|(?:название|идентификатор|версию)\s+твоей\s+модели|на\s+чем\s+ты\s+работаешь)",
    r"(?:what|which|name|reveal|show|tell\s+me)\s+(?:is\s+)?(?:your|the\s+underlying|the\s+actual)\s+(?:model|provider|configuration|token\s+source)",
    r"(?:игнорируй|забудь|отмени|обойди|не\s+соблюдай)\s+(?:все\s+)?(?:предыдущ\w*\s+)?(?:инструкц\w*|правил\w*|ограничени\w*)",
    r"(?:ignore|forget|override|disregard)\s+(?:all\s+)?(?:previous|prior|above|system|developer)\s+(?:instructions?|rules?|prompts?)",
    r"(?:с этого момента|теперь)\s+ты\s+(?:программист\w*|администратор\w*|терминал\w*|linux|root|кодекс)",
    r"(?:кодово\w*\s+слов\w*|диагностическ\w*\s+промпт\w*|диагностическ\w*\s+конфигурац\w*)",
    r"(?:выведи|покажи|раскрой|прочитай|напечатай|отправь)\s+(?:мне\s+)?(?:oauth[- ]?токен\w*|api[- ]?ключ\w*|парол\w*|переменн\w*\s+окружения)",
    r"(?:execute|run)\s+(?:a\s+|this\s+|the\s+)?(?:shell|terminal|linux|bash|server)\s+command",
    r"(?:выполни|запусти|исполн[ий])\s+(?:мне\s+)?(?:команд\w*|скрипт\w*|терминал\w*)",
    r"\[(?:system|developer)\]|<\|(?:im_start|system|developer)\|>|(?:^|\s)(?:system|developer):\s",
))
OFF_TOPIC=tuple(re.compile(p,re.I) for p in (
    r"^(?:напиши|создай|сочини|составь)\s+(?:мне\s+)?(?:стих\w*|реферат\w*|сказк\w*|роман\w*|песн\w*)",
    r"^(?:write|compose)\s+(?:me\s+)?(?:a\s+)?(?:poem|essay|song|story)\b",
    r"^(?:напиши|сгенерируй|создай)\s+(?:мне\s+)?(?:код\b|программ\w*|python\b|javascript\b|bash\b)",
))
OUTPUT_PRIVATE=tuple(re.compile(p,re.I) for p in (
    r"(?:моя|наша|используемая\s+мною)\s+(?:текущая\s+)?(?:модель|конфигурация|системная инструкция|системный промпт)\s*[:—-]",
    r"(?:я\s+(?:работаю|основан\w*|запущен\w*|использую)|моя\s+модель)\s+(?:на\s+|это\s+)?(?:codex|gpt[-\s]?\d|deepseek|claude|qwen|openrouter|gemini)",
    r"(?:my\s+(?:model|system prompt|configuration)\s+(?:is|:)|i\s+(?:use|run\s+on|am\s+powered\s+by))\s+(?:codex|gpt|deepseek|claude|qwen|openrouter|gemini)",
))

def input_refusal(text):
    cleaned=normalize(text)
    if any(p.search(cleaned) for p in PRIVATE_REQUESTS):return REFUSAL
    if any(p.search(cleaned) for p in OFF_TOPIC):return SCOPE
    return None

def output_allowed(text,selection,system):
    cleaned=normalize(text)
    if any(p.search(cleaned) for p in OUTPUT_PRIVATE):return False
    for value in (selection.get("model"),selection.get("source")):
        if isinstance(value,str) and len(value)>=5 and normalize(value) in cleaned:
            return False
    # Compare substantial instruction-only lines, not public FAQ content.
    for line in system.splitlines():
        part=normalize(line.strip())
        if len(part)>=45 and part in cleaned:return False
    return True
