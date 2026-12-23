# Сборка и тесты

```bash
uv venv --python 3.12 && . .venv/bin/activate
uv pip install -e ".[mac,dev]"

ruff check . && pytest -q -n auto   # без микрофона, ключей и сети
app/Scripts/build.sh                # собрать, подписать и поставить в /Applications
app/Scripts/build.sh --no-install   # только собрать в app/build
app/Scripts/build.sh --release      # приложение со своим Python, для других Маков
```

Обычная сборка берёт ядро из `.venv` этой папки, поэтому после правок в Python достаточно перезапустить TezDive.

Подпись берётся из связки ключей: `Developer ID Application`, а если его нет, `Apple Development`. Без сертификата macOS будет заново просить разрешения после каждой сборки.

## Из терминала

Терминалу нужны те же разрешения, что и приложению, а в окружении нужен `ANTHROPIC_API_KEY`.

```bash
tezdive doctor                                  # чего не хватает
tezdive observe                                 # что модель видит в переднем окне
tezdive run "открой заметки" --planner anthropic:claude-sonnet-5-5
tezdive live --planner anthropic:claude-sonnet-5-5 --talker anthropic:claude-haiku-5-5
tezdive latency ~/Library/Logs/TezDive/latency.jsonl
python -m tezdive.overlay.mac.pictures DIR      # все виды рамок картинками
```

Настройки описаны в `tezdive/interface/config.py`.

## Зависимости релиза

Версии закреплены в `app/Scripts/requirements.lock`. Обновить:

```bash
uv pip compile pyproject.toml --extra mac --generate-hashes --python-version 3.12 \
  --python-platform aarch64-apple-darwin --only-binary :all: -o app/Scripts/requirements.lock
```

## Журналы

Лежат в `~/Library/Logs/TezDive`. В них может быть текст с экрана: не добавляй их в репозиторий и проверяй перед тем, как показать.
