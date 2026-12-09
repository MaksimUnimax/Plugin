"""Typed proposals: the model cannot execute arbitrary commands or URLs.

A proposal is only created from a real model receipt in manager_engine.finish.
The browser shows its exact parameters; confirmation is separately authenticated.
"""
import json
from datetime import timedelta
from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .accounts import set_language
from .models import ManagerAction, Provider

PUBLIC = {"about":"/about/","install":"/about/install","support":"/manager/support/",
          "login":"/login/","register":"/register/"}
MEMBER = {"cabinet":"/","files":"/workspace/","scripts":"/scripts/","access":"/billing/",
          "support":"/manager/support/","about":"/about/","install":"/about/install"}


def navigation(a):
    values=dict(MEMBER if a["owner_id"] else PUBLIC)
    if a["owner_id"] and settings.STAGE_LINK_ENABLED:values["connect_chatgpt"]=reverse("stage_connection")
    if not settings.CUSTOMER_SIGNUP_ENABLED:values.pop("register",None)
    return values


def instructions(a):
    routes=", ".join(navigation(a))
    actions='{"action":"navigate","section":"<один разрешённый раздел>"} или {"action":"support_draft","text":"<текст обращения>"}'
    status_rule = ""
    if a["owner_id"]:
        actions+=' или {"action":"set_language","language":"ru"} (или "kk")'
        status_rule = (
            '\nДля вопроса о текущем подключении ChatGPT, в том числе сразу после проверки, '
            'верни только {"action":"read_account_state","section":"connection","language":"ru"}. '
            'Для вопроса о собственных магазинах, текущей квоте или условиях доступа '
            'верни такой же объект с section "overview". Для казахского языка укажи "kk". '
            'Сервер прочитает актуальное состояние. Прошлое состояние в переписке описывает момент предыдущего ответа. '
            'Общий вопрос о порядке подключения или о том, где посмотреть квоту, требует текстового ответа.'
        )
    return ("\nЕсли пользователь явно просит подготовить разрешённое действие, вместо обычного текста верни только один JSON-объект строго одного из форматов: "
            +actions+". Разделы: "+routes+". Не добавляй поля, URL, ID аккаунта или код. "
            "Это только предложение для подтверждения пользователем, не выполненная операция. "
            "Для обычных вопросов и объяснений возвращай текст. Не подменяй консультацию действием." + status_rule)


def parse(value,a):
    from .manager_engine import PRIVATE,validate_text,ManagerProblem
    if not isinstance(value,str) or len(value.encode())>16000:
        raise ValueError("invalid_action")
    try:v=json.loads(value)
    except (ValueError,TypeError):raise ValueError("invalid_action") from None
    if not isinstance(v,dict):raise ValueError("invalid_action")
    kind=v.get("action")
    if (kind == "read_account_state" and a["owner_id"] and set(v) == {"action", "section", "language"}
            and v["section"] in ("connection", "overview") and v["language"] in ("ru", "kk")):
        return kind, {"section": v["section"], "language": v["language"]}, ""
    if kind=="navigate" and set(v)=={"action","section"} and isinstance(v["section"],str) and v["section"] in navigation(a):
        return kind,{"section":v["section"]},"Подготовлен переход в раздел. Подтвердите открытие."
    if kind=="set_language" and set(v)=={"action","language"} and a["owner_id"] and v["language"] in ("ru","kk"):
        return kind,{"language":v["language"]},"Подготовлена смена языка кабинета. Подтвердите настройку."
    if kind=="support_draft" and set(v)=={"action","text"}:
        try:text=validate_text(v["text"])
        except ManagerProblem:raise ValueError("invalid_action") from None
        if PRIVATE.search(text):raise ValueError("private_action")
        return kind,{"text":text},"Подготовлен черновик обращения. Проверьте текст и подтвердите отправку в поддержку."
    raise ValueError("action_denied")


def render_account_state(state, section, language):
    russian = language == "ru"
    connected = state["chatgptConnection"]
    stage = state["stageChatgptConnectionStatus"]
    if russian:
        chatgpt = "ChatGPT подключён." if connected else "Подключение ChatGPT пока не подтверждено."
        statuses = {"linked": "MCP Hub Stage — привязан, проверочный вызов успешен.",
                    "pending": "MCP Hub Stage — ожидает первого успешного вызова.",
                    "unlinked": "MCP Hub Stage — привязки нет."}
    else:
        chatgpt = "ChatGPT қосылған." if connected else "ChatGPT қосылымы әлі расталған жоқ."
        statuses = {"linked": "MCP Hub Stage байланыстырылған. Тексеру сұрауы сәтті орындалды.",
                    "pending": "MCP Hub Stage бірінші сәтті сұрауды күтуде.",
                    "unlinked": "MCP Hub Stage байланыстырылмаған."}
    lines = [chatgpt, statuses[stage]]
    if section == "connection":
        return "\n".join(lines)
    stores = ", ".join(f"{label} ({state['stores'][provider]['connected']})"
                       for provider, label in Provider.choices if provider in state["stores"])
    numbers = state["workspaceQuota"]
    used, total, left = (f"{numbers[k]:,}".replace(",", " ") for k in ("used_bytes", "limit_bytes", "remaining_bytes"))
    if russian:
        lines.extend([f"Магазины: {stores}." if stores else "Магазины не подключены.",
                      f"Хранилище: занято {used} байт из {total}, свободно {left} байт.", state["sellrumAccess"]])
    else:
        lines.extend([f"Дүкендер: {stores}." if stores else "Дүкендер қосылмаған.",
                      f"Қойма: {total} байттың {used} байты пайдаланылған, {left} байт бос.",
                      "Sellrum қызметінің алғашқы шығарылымы тегін. Келешек тарифтердің шарттары бекітілген жоқ."])
    return "\n".join(lines)


def resolve_reply(turn,a,value):
    kind,params,notice=parse(value,a)
    if kind == "read_account_state":
        from .manager_engine import member_context
        return render_account_state(member_context(a), **params)
    ManagerAction.objects.create(conversation_id=turn.conversation_id,turn=turn,actor_digest=a["digest"],
        kind=kind,params=params,expires_at=timezone.now()+timedelta(minutes=15))
    return notice


def presentation(proposal):
    return {"id":str(proposal.id),"kind":proposal.kind,"params":proposal.params,
            "status":"expired" if proposal.status=="pending" and proposal.expires_at<=timezone.now() else proposal.status,
            "result":proposal.result if proposal.status=="applied" else {}}


def confirm(request,action_id,confirmed):
    from .manager_engine import actor,conversation,support,data_allowed,ManagerProblem,event,session_valid
    data_allowed()
    if confirmed is not True:raise ManagerProblem("confirmation_required",403)
    a=actor(request)
    c=conversation(a)
    if not c or not session_valid(request.session.session_key,a):raise ManagerProblem("not_found",404)
    with transaction.atomic():
        proposal=ManagerAction.objects.select_for_update().filter(pk=action_id,conversation=c,actor_digest=a["digest"]).first()
        if not proposal:raise ManagerProblem("not_found",404)
        if proposal.status=="applied":return presentation(proposal)
        if proposal.status!="pending" or proposal.expires_at<=timezone.now():raise ManagerProblem("proposal_expired",409)
        if not session_valid(request.session.session_key,a):raise ManagerProblem("access_changed",403)
        p=proposal.params
        # Check the current server registry again, never trust stored/model-supplied URLs.
        if proposal.kind=="navigate" and set(p)=={"section"} and p["section"] in navigation(a):
            result={"location":navigation(a)[p["section"]]}
        elif proposal.kind=="set_language" and set(p)=={"language"} and a["owner_id"] and p["language"] in ("ru","kk"):
            result={"language":set_language(request,p["language"])}
            # Session update is committed with the proposal so a duplicate is a readback.
            request.session.save()
        elif proposal.kind=="support_draft" and set(p)=={"text"}:
            ticket=support(request,proposal.id,p["text"],True)
            result={"ticketId":str(ticket.id),"status":ticket.status}
        else:raise ManagerProblem("action_denied",403)
        proposal.status="applied";proposal.result=result;proposal.applied_at=timezone.now()
        proposal.save(update_fields=["status","result","applied_at"])
        event("action:"+str(proposal.id),"manager_action_applied",a,c,{"kind":proposal.kind})
        return presentation(proposal)
