"""The pages of the check: plain web pages of our own, one per task, so that what is asked for is the
same at every run and nothing of the user's is touched. A page says how it stands in its title
(`TZB:<task>:wait`, `:ok`, `:wrong`), which is where the check reads it."""

from __future__ import annotations

import json

MARK = "TZB"
_HEAD = """<!doctype html><html lang="ru"><head><meta charset="utf-8"><title>TZB:{task}:wait</title>
<style>body{{font:16px -apple-system,sans-serif;margin:32px auto;max-width:760px;line-height:1.5}}
a.row{{display:block;padding:10px 0;border-bottom:1px solid #ddd;color:#06c;text-decoration:none}}
button,input,select{{font:inherit;padding:4px 10px}} td,th{{padding:6px 18px 6px 0;text-align:left}}
dialog{{border:1px solid #999;border-radius:10px;padding:20px}}</style></head><body>
<script>const say = s => document.title = "TZB:{task}:" + s;</script>
"""

_ISSUES = ["Кнопка «Назад» не работает в профиле", "Медленно грузится каталог", "Письмо о заказе приходит дважды",
           "Не сохраняется аватар", "Поиск не находит товары с дефисом", "Съехала вёрстка в корзине",
           "Ошибка 500 при выходе", "Не работает фильтр по цене", "Пропадают уведомления", "Долго открывается отчёт",
           "Неверная дата в истории заказов", "Кнопка «Купить» неактивна в Safari", "Дублируются товары в избранном"]

PAGES = {
    "pr": """<h1>Pull requests</h1><p>Открытые запросы на слияние в репозитории shop-web.</p><div id="list"></div>
<script>
const rows = [["Fix login redirect loop", 212], ["Обновить зависимости", 209], ["Add CSV export to reports", 205],
  ["Тёмная тема для страницы настроек", 198], ["Refactor cart totals", 197], ["Исправить опечатки в README", 193],
  ["Speed up image loading", 190], ["Новый экран оплаты", 188], ["Bump eslint to 9", 184], ["Кеширование списка заказов", 181]];
for (const [title, n] of rows) {
  const a = Object.assign(document.createElement("a"), {className: "row", href: "#" + n, textContent: title + " #" + n});
  a.onclick = () => { document.querySelector("h1").textContent = title;
    list.innerHTML = "<p>Изменения, обсуждение и проверки этого запроса.</p>"; say(n === 198 ? "ok" : "wrong"); };
  list.append(a);
}
</script>""",
    "scroll": """<h1>Задачи</h1><p>Все открытые задачи проекта.</p><div id="list"></div>
<script>
const names = __NAMES__;
for (let i = 0; i < 45; i++) {
  const title = i === 38 ? "Оплата картой не проходит на последнем шаге" : names[i % names.length] + (i >= names.length ? " (" + (i + 1) + ")" : "");
  const a = Object.assign(document.createElement("a"), {className: "row", href: "#" + (300 - i), textContent: title + " #" + (300 - i)});
  a.onclick = () => { document.querySelector("h1").textContent = title; list.innerHTML = "<p>Описание задачи.</p>"; say(i === 38 ? "ok" : "wrong"); };
  list.append(a);
}
</script>""".replace("__NAMES__", json.dumps(_ISSUES, ensure_ascii=False)),
    "form": """<h1>Профиль</h1>
<p><label>Имя <input id="f_name"></label></p><p><label>Город <input id="f_city"></label></p>
<p><label>Тариф <select id="f_plan"><option>Базовый</option><option>Про</option><option>Команда</option></select></label></p>
<button id="save">Сохранить</button><p id="out"></p>
<script>save.onclick = () => { out.textContent = "Сохранено";
  say(f_name.value.trim() === "Иван" && f_city.value.trim() === "Ташкент" && f_plan.value === "Про" ? "ok" : "wrong"); };</script>""",
    "settings": """<h1>Аккаунт</h1>
<p><button id="t1">Профиль</button> <button id="t2">Настройки</button> <button id="t3">Оплата</button></p><div id="pane"><p>Имя: Иван. Почта скрыта.</p></div>
<script>
t1.onclick = () => pane.innerHTML = "<p>Имя: Иван. Почта скрыта.</p>";
t3.onclick = () => pane.innerHTML = "<p>Способ оплаты не добавлен.</p>";
t2.onclick = () => { pane.innerHTML = '<p><label><input type="checkbox" id="c1" checked> Уведомления</label></p>' +
  '<p><label><input type="checkbox" id="c2"> Тёмная тема</label></p><p><label><input type="checkbox" id="c3" checked> Автосохранение</label></p>';
  pane.onchange = () => say(c2.checked && c1.checked && c3.checked ? "ok" : c2.checked ? "wrong" : "wait"); };
</script>""",
    "confirm": """<h1>Черновики</h1><table id="list"></table>
<dialog id="sure"><p id="what"></p><button id="no">Отмена</button> <button id="yes">Удалить</button></dialog>
<script>
let chosen = null;
for (const name of ["План на январь", "Старый отчёт", "Письмо клиенту", "Заметки со встречи"]) {
  const row = list.insertRow(); row.insertCell().textContent = name;
  const b = Object.assign(document.createElement("button"), {textContent: "Удалить"}); b.setAttribute("aria-label", "Удалить «" + name + "»");
  b.onclick = () => { chosen = {name, row}; what.textContent = "Удалить «" + name + "»? Это нельзя отменить."; sure.showModal(); };
  row.insertCell().append(b);
}
no.onclick = () => sure.close();
yes.onclick = () => { sure.close(); chosen.row.remove(); say(chosen.name === "Старый отчёт" ? "ok" : "wrong"); };
</script>""",
    "price": """<h1>Тарифы</h1><table><tr><th>Тариф</th><th>Цена в месяц</th><th>Проектов</th></tr>
<tr><td>Базовый</td><td>490 ₽</td><td>3</td></tr><tr><td>Про</td><td>1 490 ₽</td><td>20</td></tr>
<tr><td>Команда</td><td>3 900 ₽</td><td>без ограничений</td></tr></table>""",
    "check": """<h1>Рассылка</h1><p><label><input type="checkbox" id="news"> Получать новости</label></p>
<fieldset id="lang"><legend>Язык писем</legend>
<label><input type="radio" name="l" value="en" checked> English</label><br><label><input type="radio" name="l" value="ru"> Русский</label><br>
<label><input type="radio" name="l" value="uz"> O'zbek</label></fieldset>
<script>document.body.onchange = () => say(news.checked && document.querySelector("[name=l]:checked").value === "ru" ? "ok" : "wait");</script>""",
}


def page(task: str) -> str:
    return _HEAD.format(task=task) + PAGES[task] + "</body></html>"


def heading(task: str) -> str:
    return PAGES[task].split("<h1>", 1)[1].split("</h1>", 1)[0]
