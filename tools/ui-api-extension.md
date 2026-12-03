# Расширение UI API v1 и оформление панели окна

Расширение совместимо с существующими пакетами API v1. Узнайте список
доступных методов в GET /api/v1/capabilities. На сборке, где маршрут
отсутствует, используйте базовые методы v1.

Как и базовые команды, все методы требуют токен текущего сеанса в заголовке
Authorization. Для POST нужен JSON-объект. Действия, меняющие состояние,
могут вернуть 409, если приложение занято. Ответ accepted подтверждает
приём команды. Состояние фоновых действий читается отдельным запросом.

## Данные и команды

| Метод | Вход и результат |
| --- | --- |
| GET capabilities | Версия, возможности базового манифеста, массивы get, post и nativeSections, версия оформления dialogStyle |
| GET overview | Версии ядра и прокси, состояние службы, качество сети, активные профили и признак подбора |
| GET appearance | theme, animations, cardStyle, smoothPages, floatingToasts |
| POST set-appearance | Объект values с любым подмножеством полей из appearance. Возвращает сохранённые значения |
| GET profiles | Массив profiles с именем, состоянием и кратким описанием |
| POST set-profile | name и enabled. Включает либо останавливает существующий профиль |
| GET list-types | Массив lists с ID, заголовком и типом domain или ip |
| POST read-list | id из list-types. Возвращает entries и invalidCount |
| POST save-list | id и entries. Сохраняет записи, оставляет комментарии и возвращает список. Размер JSON до 128 КиБ |
| GET proxy-settings | Объект values с портом, параметрами Cloudflare и производительности |
| POST set-proxy-settings | Объект values с полями из proxy-settings. При необходимости перезапускает прокси |
| GET autopick | Признаки running и preparing, текст progress и итоговый report |
| POST start-autopick | mode со значением services или dpi, необязательный массив services с именами выбранных сервисов |
| POST cancel-autopick | Пустой объект, останавливает запущенный подбор |
| POST apply-autopick | Пустой объект, применяет лучшую стратегию из последнего результата |
| GET diagnostics | running, failed и массив findings с id, severity и title |
| POST run-diagnostics | Пустой объект, начинает системную диагностику |
| GET updates | checking и массив доступных updates с component, current и latest |
| POST check-updates | Пустой объект, начинает проверку обновлений |
| POST open-native | section из nativeSections. Показывает штатный раздел приложения |

У всех методов таблицы префикс /api/v1/. В частности, можно вызвать
POST /api/v1/open-native с JSON {"section":"profiles"} для создания или
редактирования профиля в штатном редакторе.

Штатные разделы также используются для импорта и экспорта файлов, создания
стратегий, просмотра полного журнала, исправления найденных проблем,
работы с секретами, установки и удаления компонентов. Доступны dashboard,
strategies, autopick, lists, profiles, telegram, diagnostics, updates,
settings, support, logs и help. Переход завершает активную оболочку на этот
сеанс, оставляя выбранную основную оболочку в настройках.

## Совместимость с версией ZapretXmel

В новых и обновляемых пакетах указывайте `appCompatibility` в `manifest.json`.

```json
{
  "api": 1,
  "appCompatibility": {
    "minimum": "0.6.3",
    "testedWith": "0.6.3"
  }
}
```

- `minimum` — самая ранняя версия ZapretXmel, на которой работает пакет.
  Версии ZapretXmel с этой проверкой отклонят пакет, если он требует более свежую сборку.
- `testedWith` — версия, на которой автор прогнал заявленные проверки.
  Это поле справочное. На более свежем ZapretXmel оболочка продолжит запускаться.
- `api` — отдельная версия контракта. Метод `GET /api/v1/capabilities` возвращает
  `appVersion` и список доступных команд. Проверяйте наличие новых возможностей
  перед их использованием, если заявляете поддержку более ранних сборок.

Допустимы номера вида `0.6.3` и `0.6.3-rc.1`. Релиз выше соответствующей
тестовой сборки. Для локального предпросмотра нового пакета эти поля обязательны.
Старые опубликованные пакеты без `appCompatibility`
по-прежнему проверяются по полю `api`.

## Внешний вид верхней панели

Добавьте необязательный объект titlebar на верхний уровень manifest.json.

~~~json
{
  "titlebar": {
    "background": "#223044",
    "foreground": "#F8FAFC",
    "button": "#2E445F",
    "accent": "#87C9FF",
    "radius": 10
  }
}
~~~

Цвета задаются как #RRGGBB, скругление как целое число от 0 до 12.
Нативная панель содержит кнопки возврата, сворачивания, разворачивания и закрытия.
`titlebar` настраивает оформление панели. Хост размещает кнопки, подбирает
читаемый цвет при низком контрасте и использует системную палитру в режиме
высокой контрастности. Панель остаётся доступной при зависании страницы.


## Чек-лист перед отправкой оболочки

1. **Оформите верхнюю панель в первом черновике.** Задайте в манифесте
   `titlebar.background` и `titlebar.foreground` под палитру своей оболочки.
   Подберите `titlebar.accent` для стрелки возврата, `titlebar.button` для её
   подсветки и `titlebar.radius` для скругления. Если нужна своя навигация,
   разместите её в HTML под оконной панелью.
2. **Откройте весь интерфейс в ZapretXmel 0.6.4 или новее.** Используйте
   `--preview-shell` и проверьте узкое окно примерно 340 × 460, обычное окно
   и развёрнутый режим. Оконные кнопки должны оставаться видимыми, а меню
   оболочки и длинные подписи должны помещаться без горизонтальной прокрутки.
3. **Проверьте стрелку возврата в работе.** При наведении видны подсветка
   и подсказка. Левый клик возвращает штатный интерфейс. Правый клик
   открывает подтверждение скрытия. После подтверждения проверьте возврат
   через значок ZapretXmel в трее. При следующем открытии оболочки стрелка
   снова видна.
4. **Проверьте читаемость.** Посмотрите верхнюю панель в поддерживаемых темой
   палитрах, при масштабе Windows 100% и 125% и с высокой контрастностью.
   Пройдите кнопки клавишей Tab и проверьте, что видно, какой элемент в фокусе.
5. **Проверьте состояния интерфейса.** В сценарии для PR включите пустые
   списки, занятое приложение и завершённый сеанс. Для новых функций
   сверяйте доступность методов через `capabilities`. Приложите снимок всего
   окна в обычном и узком размере, чтобы было видно, как ваш верх сочетается
   с кнопкой возврата.

## Дополнительные сценарии

Маршруты ниже доступны после проверки через GET /api/v1/capabilities.
Поля get и post описывают методы, а nativeCommands перечисляет штатные действия.
Все запросы используют тот же токен сеанса, что и остальные методы API v1.

| Метод | Параметры и результат |
|---|---|
| POST apply-strategy | name. Выбирает стратегию и перезапускает обход |
| POST check-strategies | Пустой объект. Проверяет запускаемость стратегий |
| POST merge-strategies | Пустой объект. Собирает стратегию по итогам подбора и запускает перепроверку |
| GET network-diagnostics | running и текст результата сетевой проверки |
| POST run-network-diagnostics | action из flush-dns, dns, connection, trace, mtu. Для dns, connection и trace можно задать host |
| POST quick-check | Пустой объект. Проверяет сервисы с текущим состоянием обхода |
| GET connection-check | running, repairing и последний результат проверки |
| POST cancel-repair | Пустой объект. Останавливает починку |
| POST font-support | family. Проверяет наличие шрифта, пригодность, кириллицу и латиницу |
| POST set-font | family. Меняет шрифт штатного интерфейса. Пустая строка возвращает системный |
| POST strategy-details | name. Набор секций стратегии, избранное, историческая стабильность и оценки сервисов |
| POST set-favorite | name и enabled. Идемпотентно добавляет стратегию в избранное или убирает из него |
| POST duplicate-strategy | name. Создаёт отдельную копию и возвращает её name |
| POST read-profile | name. Возвращает addresses, tcpPorts, udpPorts и autoStart |
| POST save-profile | name, addresses, tcpPorts, udpPorts, autoStart. create=true создаёт профиль; по умолчанию меняется существующий. Для правки профиль должен быть остановлен |
| POST edit-profile | name. Открывает редактор существующего профиля для переименования или привязки приложения |
| POST remove-profile | name. Запрашивает подтверждение удаления остановленного профиля |
| POST parse-list | id из list-types и text. Возвращает entries и invalid, не изменяя файл |
| POST refresh-list-catalog | Пустой объект. Запускает загрузку списка одобренных записей |
| GET list-catalog | running, массив lists, результат запроса записи либо error |
| POST fetch-catalog-list | id из последнего результата загрузки. Загружает entries, target и invalidCount через list-catalog |
| POST read-logs | source со значением app, proxy или engine и limit от 1 до 2000. Любые ключи прокси из вывода скрываются |
| POST install-component | component со значением app, core или proxy. Передаёт действие штатному обновлятору |
| POST rotate-proxy-key | Открывает штатное подтверждение смены ключа |
| POST open-proxy-link | Открывает подключение в Telegram штатным способом |
| GET app-settings | Читает параметры запуска, сворачивания, наблюдателя и проверки |
| POST set-app-settings | values с любым подмножеством полей из app-settings |
| POST native-command | command из nativeCommands. Запускает конкретное штатное действие |

Для импорта каталога дождитесь running=false, покажите записи пользователю и
сохраните согласованные изменения в списке target через save-list.
read-logs скрывает распознанные ключи прокси, имя пользователя, MAC-адреса и IPv4.
Внешние оболочки не получают ключ подключения к прокси и ключи провайдеров ИИ.

Параметры app-settings включают startBypassOnLaunch, startProxyOnLaunch,
startMinimized, minimizeToTray, pauseForVpn, watchEnabled, watchAutoswitch и autopickStopEarly
со значениями true/false. Числовые параметры watchIntervalMinutes, probeTimeout
и probeParallel имеют диапазоны 1–240, 2–30 и 1–32 соответственно.

В proxy-settings доступны все поля формы настройки, включая dc_ip,
cfproxy_user_domain, cfproxy_worker_domain и соответствующие переключатели.
В массивах указывайте по одному правилу или домену в элементе.

### Штатные действия

Действия с системными диалогами открывают нужный экран штатного интерфейса
и завершают текущий сеанс оболочки. Выбор основной оболочки сохраняется.
Ответ accepted означает, что запрос принят. Пользователь может отменить действие
в диалоге, а установка или диагностика может завершиться ошибкой.

| Область | Команды |
|---|---|
| Стратегии | add-strategy |
| Профили | new-profile, record-profile |
| Списки | import-list, export-list |
| Подбор | autopick-targets |
| Диагностика | repair, ai-diagnostics, clear-discord-cache |
| Настройки | launch-settings, appearance-settings, check-settings, bundle-settings, file-settings, uninstall-settings, community-shells |
| Резервные копии | export-backup, import-backup |
| Поддержка и журналы | collect-support-report, open-log-folder |


## Оформление диалогов ZapretXmel

Добавьте необязательный объект `dialogs` на верхний уровень `manifest.json`.
Поле `dialogStyle: 1` в ответе `GET /api/v1/capabilities` означает, что приложение
поддерживает это оформление.

```json
{
  "dialogs": {
    "background": "#101827",
    "header": "#172238",
    "surface": "#202e47",
    "border": "#435674",
    "foreground": "#f0f5ff",
    "muted": "#b2c2d9",
    "accent": "#8bc5ff",
    "width": 520,
    "padding": 24,
    "buttonRadius": 12,
    "actionAlignment": "stretch"
  }
}
```

Все цветовые поля принимают `#RRGGBB`. `surface` задаёт фон обычных кнопок
и полей ввода. Хост подбирает читаемый цвет текста, если выбранный цвет
сливается с фоном. `width` принимает целые числа от 360 до 720, `padding`
от 12 до 32, `buttonRadius` от 0 до 20. `actionAlignment` задаёт расположение
кнопок: `left`, `right` или `stretch` для одинаковой ширины. Пропущенные
параметры берутся из штатной темы.

Настройки применяются к диалогам, которые показывают методы текущего сеанса
оболочки. Например, `remove-profile` и `start-update`. Сообщение, кнопки и
результат подтверждения обрабатывает приложение. Файловые окна Windows,
возврат к штатному интерфейсу и диалоги на штатных страницах используют
оформление своих окон.

Для проверки запустите предпросмотр своей оболочки и вызовите
`remove-profile` для тестового остановленного профиля. Убедитесь, что диалог
подхватил палитру и что «Отмена» оставляет профиль на месте.


## Обновление, резервные копии и приложения профилей

Следующие операции работают в текущем сеансе оболочки. Для выбора локального
файла или подтверждения показывается диалог ZapretXmel. Оформление подтверждений
можно задать в `dialogs`. Путь к файлу
остаётся в приложении. После диалога оболочка продолжает работать.

| Метод | Параметры и результат |
|---|---|
| POST start-update | component из app, core, proxy. Запрашивает подтверждение и запускает установку |
| POST restart-for-update | Пустой объект. Предлагает запустить подготовленную версию приложения |
| POST transfer-backup | direction из import и export. После выбора файла возвращает fileCount и, для импорта, skippedCount |
| POST choose-profile-application | name существующего остановленного профиля. Открывает выбор .exe и возвращает обновлённый profile |
| GET operation-status | operation со сведениями о последней операции этого сеанса или null |

POST возвращает accepted и operationId. Сопоставьте идентификатор с полем id
в operation-status. Возможные состояния state — waiting (диалог), running,
done, cancelled и failed. При failed доступно поле error. Можно опрашивать
статус раз в 500–1000 мс. Для установки передаётся percent, а после успешной
установки — version. При обновлении самой программы restartRequired=true
означает, что сборка подготовлена и ждёт отдельного подтверждения перезапуска.

Сначала вызовите check-updates. В updates поле source содержит app, core или
proxy, а stagedVersion содержит версию, уже ожидающую перезапуска.
Сборки из исходников и Scoop обновляются своим способом.
Для установки программы нужен результат успешной проверки. Для отсутствующего
ядра или прокси можно вызвать start-update без найденной записи.
После обновления ядра обход включается пользователем, как при штатной ручной
установке. Старый маршрут install-component сохраняет прежний переход
на стандартный экран для тем, которые на него рассчитывают.

remove-profile также возвращает operationId. Удаление выполняется после
подтверждения и только для остановленного профиля. Для ручного редактирования
профиля внутри темы используйте read-profile, save-profile и
choose-profile-application.


## Запись профиля, диагностика с ИИ и системные настройки

| Метод | Параметры и результат |
|---|---|
| GET record-apps | Программы, доступные для записи. apps содержит id, title и имя executable без полного пути |
| POST start-profile-record | id из последнего результата record-apps. Запрашивает подтверждение записи |
| GET profile-record | running, hasRecording, число points и error |
| POST save-profile-record | name нового профиля и необязательный minHits от 1 до 20, по умолчанию 2. Завершает запись и сохраняет профиль |
| POST cancel-profile-record | Пустой объект. Отбрасывает текущую запись |
| GET ai-providers | id, title, список предлагаемых models и hasKey для каждого поставщика |
| POST configure-ai-key | provider. Открывает защищённое поле ввода в диалоге приложения |
| POST ai-models | provider. Загружает models через operation-status |
| POST run-ai-diagnostics | provider, model и problem. После штатного подтверждения отправляет снимок и возвращает analysis |
| POST ai-history | clear=true запрашивает очистку, иначе подтверждает выдачу entries через operation-status |
| GET system-settings | Режим запуска, автозапуск, значок трея, масштаб, ярлыки, игровой фильтр и режим IP-набора |
| POST set-run-mode | mode из service и process. Применяется при следующем запуске обхода |
| POST set-tray-style | style из trayStyles |
| POST set-windows-autostart | enabled. Включение подтверждается в отдельном диалоге |
| POST set-shortcut | kind из desktop и start_menu и enabled |
| POST set-game-filter | mode из disabled, all, tcp и udp, tcpRange и udpRange с диапазонами портов |
| POST set-ipset-mode | mode из any, none и loaded |
| GET fake-packets | Доступные sources и активные slots сборки |
| POST set-fake-packet | slot и source из fake-packets |
| POST set-ui-scale | scale из scales. После подтверждения приложение перезапускается |
| POST relocate-installation | Пустой объект. Штатный выбор папки и подтверждение переноса программы |
| POST remove-component | component из core, proxy и all. Удаление выполняется после отдельного подтверждения |
| POST start-repair | Пустой объект. Запрашивает подтверждение починки; состояние видно в connection-check |
| POST import-strategy | Пустой объект. Выбор локального .bat, подтверждение и добавление стратегии |
| POST transfer-list | id списка и direction из import и export; импорт возвращает записи для проверки и последующего save-list |
| POST clear-discord-cache | Пустой объект. Подтверждает очистку с закрытием Discord и возвращает результат |
| POST support-report | Пустой объект. После согласия возвращает обезличенный отчёт в text |
| GET help-content | Markdown штатной справки |
| GET release-notes | Локальная история изменений releases |
| POST export-diagnostics | Необязательное problem. Выбирает папку и сохраняет диагностический ZIP |
| POST open-host-item | item из logs-folder, probe-targets и shells. Открывает проводник, редактор целей или штатный каталог оболочек |
| GET maintenance | Политика обновлений, coreBackups, состояние hosts и скачанного IP-набора |
| POST set-update-policy | autoUpdate, testingBuilds и ignoredUpdates с источниками app, core, proxy |
| POST rollback-core | id из coreBackups; откат выполняется после подтверждения |
| POST set-hosts | enabled; после подтверждения добавляет или удаляет только управляемую секцию |
| POST refresh-ipset | Пустой объект. Загружает штатный список IP |
| GET vpn-targets | Доступные адаптеры и описание текущего источника VPN |
| POST set-vpn-target | kind из auto, adapter и application. Для adapter передаётся adapter, для application открывается выбор .exe |

Полный путь к записываемому приложению и ключ поставщика хранятся на стороне
ZapretXmel. Повторный GET record-apps выдаёт новые идентификаторы. При закрытии
сеанса незавершённая запись отбрасывается. Операции с диалогами возвращают
operationId. Отмена доступна в operation-status. Текст ответа поставщика
диагностики отображайте как обычный текст.

Существующие native-command и open-native продолжают открывать штатные
действия для оболочек, которые используют этот переход.
