#!/usr/bin/env python3
"""Вывести актуальные правила Plugin перед сообщением в чат."""

import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RULE_LINK = re.compile(r"\]\((docs/rules/[\w.-]+\.(?:md|txt))\)")
MESSAGE_PROMPT = (
    "Ты исполнитель проекта Plugin. Полностью прочитай весь вывод этого скрипта и выполни правила. "
    "До полного чтения и выполнения требований, применимых к следующему действию, "
    "тебе запрещено продолжать работу по поручению, запускать рабочие команды, "
    "изменять файлы или писать в чат. "
    "Перед каждым сообщением перечитай последние 20 сообщений этого чата, "
    "включая сообщения владельца и свои ответы и комментарии. "
    "Если сообщений меньше 20, перечитай все. "
    "Определи исходное поручение, действующие уточнения и незавершённый шаг. "
    "Если поручение началось раньше, восстанови его по предыдущему контексту. "
    "До каждого сообщения проверь фактические изменения, команды и результаты с начала поручения. "
    "Сверь их и следующий шаг с границами текущего этапа и полным запретом на бизнес-скрипты в Sellrum. "
    "В каждом сообщении напиши отдельную строку «Сверка с планом/ТЗ — …». "
    "Назови факт, подтверждение, пункт плана или ТЗ и объясни соответствие с учётом уточнений владельца. "
    "Если изменений нет, укажи это и обоснуй следующий шаг. При нарушении напиши «не соответствует», "
    "назови отклонение и исправление. Не продолжай действие за пределами поручения. "
    "Проверь все обязательные пункты поручения и сразу выполни следующий доступный шаг в его пределах. "
    "Всё ТЗ выполняй только при поручении на весь объём. "
    "При внешнем блокере сначала выполни независимые шаги, затем назови незакрытые ID, причину и необходимое действие. "
    "Перед отправкой сообщения сам сверь его с правилами, включая разделы 7 и 8 регламента Октопорта."
)


def main() -> int:
    try:
        project_rules = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
        linked_rules = list(dict.fromkeys(RULE_LINK.findall(project_rules)))
        if not linked_rules:
            raise ValueError("в AGENTS.md отсутствуют ссылки на регламенты в docs/rules/")
        sources = [("AGENTS.md", project_rules)]
        for name in linked_rules:
            sources.append((name, (ROOT / name).read_text(encoding="utf-8")))
        for name, content in sources:
            if not content.strip():
                raise ValueError(f"пустой документ {name}")
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Не удалось прочитать правила Plugin: {error}", file=sys.stderr)
        return 1

    sys.stdout.reconfigure(encoding="utf-8")
    print(f"{MESSAGE_PROMPT}\n")
    for name, content in sources:
        print(f"=== {name} ===")
        sys.stdout.write(content)
        if not content.endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
