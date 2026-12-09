# Участие в разработке

Репозиторий команды размещается в Mos.Hub. `main` предназначена для стабильной демонстрационной версии. Прямая работа в `main` запрещена. `develop` служит интеграционной веткой. Ветки участников `feat/backend`, `feat/vision`, `feat/visibility`, `feat/performance` и `feat/frontend` создаются от `develop`. Изменения проходят Merge Request в `develop`, а демонстрационная версия — Merge Request из `develop` в `main`.

Сообщения коммитов оформляйте по Conventional Commits. Допустимые типы — `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `ci`, `chore`. Пример: `docs(protocol): clarify source timestamps`.

В Merge Request укажите назначение изменения, затронутые контракты, выполненные проверки и известные ограничения. Выполните локальные проверки модуля. Изменения интерфейсов согласуйте с владельцами затронутых компонентов.
