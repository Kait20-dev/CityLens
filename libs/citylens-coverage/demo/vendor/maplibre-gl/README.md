# MapLibre GL JS 6.22.0 (копия для офлайн-стенда)

Файлы взяты без изменений из npm-пакета `maplibre-gl@6.22.0`
(`npm pack maplibre-gl@6.22.0`, каталог `dist/`). Лицензия BSD-3-Clause —
`LICENSE.txt` из того же пакета.

Зачем копия: стенд должен открываться без доступа к сети и без сборки.
Используется ES-модульная сборка; веб-воркер загружается относительно
`maplibre-gl.mjs`, поэтому страницу нужно открывать по HTTP.

| Файл | Байт | SHA-256 |
|---|---:|---|
| maplibre-gl.mjs | 1 130 566 | 69AABD76B8F12C0EA23AD7BAA1AA2450BF03779260C27CEC184C17DB25468DBC |
| maplibre-gl-worker.mjs | 524 620 | 14531AFED0D916EE11AE33D6BE255A0ED815E705F4215CF7BF742C871290F850 |
| maplibre-gl.css | 71 387 | 6AB12996C35314B14B2D5FDB0A151BC40C20A94A3B8EF02128C8E82202CE6CF2 |
| LICENSE.txt | 5 984 | EE5FC05A0677EAF69601D2C7DB0D9ECD6CC27C3ABC1D0733BC9ED34707CF8EF2 |

Обновление: заменить файлы из нового пакета той же структуры и пересчитать
хеши (`Get-FileHash -Algorithm SHA256`).
