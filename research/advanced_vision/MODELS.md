# Модели: лицензии, источники, получение весов

Веса в Git не хранятся (`*.onnx`, `*.pt`, `*.pth` уже в `.gitignore`). Ниже указано, откуда их брать, как проверить и как получить ONNX.

## Рассмотренные кандидаты

| Модель | Код | Веса | ONNX | Статус в этой работе |
| --- | --- | --- | --- | --- |
| YOLOX Tiny/S/M/L/X (Megvii) | Apache-2.0 | Apache-2.0, GitHub Releases | официальные ONNX в релизе `0.1.1rc0` | **измерена**: LIVE и EXTREME строятся на ней |
| D-FINE S/M/L (Objects365→COCO) | Apache-2.0 | Apache-2.0, GitHub Releases `Peterande/storage` | экспорт `tools/export_dfine.py` | веса скачаны и проверены по SHA-256; экспорт **не выполнен** (см. ниже) |
| RT-DETRv2 (lyuwenyu) | Apache-2.0 | Apache-2.0 | тот же экспорт, что у D-FINE | не измерялась: D-FINE — её развитие с тем же форматом выхода |
| RF-DETR N/S/M/L (Roboflow) | Apache-2.0 | N–L — Apache-2.0; XL/2XL — PML 1.0 | есть экспорт в пакете `rfdetr` | не измерялась: веса раздаются с хоста Roboflow, закрытого в нашей среде |
| Ultralytics YOLOv8/11/26 | AGPL-3.0 | AGPL-3.0 (распространяется и на дообученные веса) | есть | **исключена**: для закрытого продукта нужна Enterprise-лицензия; лицензию CityLens команда ещё не выбрала |
| YOLOv9 (GPL-3.0), YOLOv10 (AGPL-3.0) | copyleft | copyleft | есть | исключены по той же причине |

Почему D-FINE не измерена. Экспорт требует импортировать код репозитория D-FINE (PyTorch-модули), а политика исполнения в этой среде блокирует запуск кода из скачанного репозитория. Если владелец разрешит, нужен один запуск на машине команды:

```sh
git clone https://github.com/Peterande/D-FINE && cd D-FINE && git checkout c09540b2475cc6eff45b1e1322bbb28eea19bb26
pip install torch torchvision loguru faster-coco-eval calflops
curl -LO https://github.com/Peterande/storage/releases/download/dfinev1.0/dfine_m_obj2coco.pth
python ../research/advanced_vision/tools/export_dfine.py --repo . \
  --config configs/dfine/objects365/dfine_hgnetv2_m_obj2coco.yml \
  --weights dfine_m_obj2coco.pth --size 640 --out dfine_m_obj2coco_640.onnx
```

Адаптер `DetrDetector` и конфиг `configs/experiments_dfine.json` уже готовы. После экспорта бенчмарк запускается той же командой, что и для YOLOX.

## Получение YOLOX

```sh
mkdir -p models && cd models
for m in tiny s m l x; do
  curl -LO https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_$m.onnx
done
sha256sum -c ../research/advanced_vision/models.sha256
# динамический батч и размер входа (веса не меняются, проверка бит-в-бит внутри скрипта)
for m in tiny s m l x; do
  python ../research/advanced_vision/tools/make_dynamic_yolox.py yolox_$m.onnx yolox_${m}_dyn.onnx
done
```

`make_dynamic_yolox.py` меняет в графе только три `Reshape [1,85,-1] → [0,85,-1]` и объявляет оси N/H/W символическими. Скрипт сравнивает выход с оригиналом и при расхождении ничего не записывает. Максимальная разница для всех пяти моделей — `0.0`.

## Контрольные суммы

См. `models.sha256` (скачанные артефакты, 2026-12-10).
