"""Plain guest reply validation. Historical analytics field vocabulary is retained."""

FIELDS=("marketplace","need","objection","workstyle","readiness")
STEPS=("none","description","registration","connection","support","payment","clarify")

def conversational_text(text):
    if not isinstance(text,str) or not text.strip() or len(text.encode())>16000:
        raise ValueError("invalid_answer_text")
    result=text.strip()
    # Do not publish a service object as a chat message. No parsing of
    # auxiliary metadata is required to accept ordinary language.
    if result.startswith(("{","\x60\x60\x60")):
        raise ValueError("invalid_answer_text")
    return result
