"""Store a dedicated Sellrum Direct QA bot token from an interactive root terminal."""
import getpass
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import warnings


def main():
    folder = Path("/opt/sellrum-direct-public-qa")
    target = folder / "telegram.env"
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        sys.exit("Нужен личный интерактивный терминал. Ввод из файла или чата отключён.")
    if os.geteuid() != 0:
        sys.exit("Для записи в закрытую конфигурацию QA выполните команду с sudo.")
    for path in (Path("/"), folder.parent, folder):
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            sys.exit("Проверьте владельца и права каталога QA.")
    if os.path.lexists(target):
        sys.exit("Файл Telegram уже существует. Изменений нет.")
    warnings.simplefilter("error", getpass.GetPassWarning)
    try:
        token = getpass.getpass("Вставьте токен нового бота Sellrum QA и нажмите Enter. Ввод скрыт. ").strip()
    except (getpass.GetPassWarning, KeyboardInterrupt, EOFError, OSError):
        sys.exit("Скрытый ввод прерван. Изменений нет.")
    if not re.fullmatch(r"[0-9]+:[a-zA-Z0-9_-]{20,}", token):
        sys.exit("Формат токена не распознан. Изменений нет.")
    os.umask(0o077)
    with tempfile.NamedTemporaryFile(dir=folder, mode="w", encoding="ascii") as temp:
        temp.write("SELLRUM_TELEGRAM_TOKEN=" + token + "\n")
        temp.flush()
        os.fsync(temp.fileno())
        try:
            os.link(temp.name, target)
        except FileExistsError:
            sys.exit("Конфигурация уже создана. Существующий файл сохранён.")
    print("Токен QA сохранён. Службы не перезапускались. Сообщений нет.")


if __name__ == "__main__":
    main()
