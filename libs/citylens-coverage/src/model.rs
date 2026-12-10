//! Входная модель района и параметры расчёта.
//!
//! Все координаты — метры локальной системы района (x — восток, y — север).
//! Географическая привязка задаётся [`GeoAnchor`] и используется только при экспорте.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::camera::CameraConfig;
use crate::crs::GeoAnchor;
use crate::error::{CoverageError, Result};
use crate::geom::{self, Region};
use crate::obstacles::Obstacle;

/// Кольца полигона: внешнее, затем отверстия.
pub type Rings = Vec<Vec<[f64; 2]>>;

/// Вид пешеходного пространства.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ZoneKind {
    Sidewalk,
    Crosswalk,
    Plaza,
    ParkPath,
    TransitStop,
    Courtyard,
    Passage,
    Yard,
    Intersection,
}

/// Интенсивность пешеходного движения (синтетическая разметка).
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Intensity {
    Low,
    Medium,
    High,
}

/// Пешеходная зона — часть исследуемой территории S.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct WalkZone {
    pub id: String,
    #[serde(default)]
    pub name: String,
    pub kind: ZoneKind,
    /// Полигоны зоны (каждый — набор колец).
    pub polygons: Vec<Rings>,
    #[serde(default)]
    pub block_id: Option<String>,
    pub intensity: Intensity,
    /// Явный вес приоритета; если не задан — из [`PriorityWeights`].
    #[serde(default)]
    pub priority: Option<f64>,
}

/// Квартал.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Block {
    pub id: String,
    pub name: String,
    pub rings: Rings,
    /// Заложенная в синтетический сценарий структура наблюдения (описание).
    #[serde(default)]
    pub profile: String,
}

/// Вид объекта подложки (только визуализация, в расчётах не участвует).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BasemapKind {
    Carriageway,
    Lawn,
    Water,
    Median,
    TramTrack,
}

/// Объект подложки.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct BasemapFeature {
    pub id: String,
    pub kind: BasemapKind,
    pub polygons: Vec<Rings>,
    #[serde(default)]
    pub name: String,
}

/// Точечный ориентир (остановка, вход) для подписи на карте.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Landmark {
    pub id: String,
    pub kind: String,
    pub name: String,
    pub position: [f64; 2],
}

/// Участок, где реестр камер заведомо неполон.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct RegistryGap {
    pub id: String,
    pub rings: Rings,
    pub reason: String,
}

/// Возможная область размещения камеры с неизвестным положением.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct UnlocatedScope {
    pub camera_id: String,
    pub rings: Rings,
}

/// Сведения о полноте реестра камер.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Registry {
    /// Реестр объявлен полным: вне перечисленных камер наблюдения нет.
    pub declared_complete: bool,
    #[serde(default)]
    pub gaps: Vec<RegistryGap>,
    /// Области возможного размещения камер без координат. Если для такой
    /// камеры области нет, возможное покрытие консервативно равно всей S.
    #[serde(default)]
    pub unlocated_scopes: Vec<UnlocatedScope>,
}

/// Район: инфраструктура, пешеходная территория и камеры.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct District {
    pub id: String,
    pub name: String,
    /// Признак синтетических данных. Обязателен для демонстрационного района.
    pub synthetic: bool,
    #[serde(default)]
    pub generator: Option<String>,
    #[serde(default)]
    pub seed: Option<u64>,
    pub anchor: GeoAnchor,
    /// `[min_x, min_y, max_x, max_y]`, м.
    pub bounds: [f64; 4],
    pub blocks: Vec<Block>,
    pub obstacles: Vec<Obstacle>,
    pub zones: Vec<WalkZone>,
    #[serde(default)]
    pub basemap: Vec<BasemapFeature>,
    #[serde(default)]
    pub landmarks: Vec<Landmark>,
    pub cameras: Vec<CameraConfig>,
    #[serde(default)]
    pub registry: Registry,
}

/// Веса приоритета пешеходных пространств — параметры модели, а не измерения.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct PriorityWeights {
    pub by_kind: BTreeMap<ZoneKind, f64>,
    pub by_intensity: BTreeMap<Intensity, f64>,
}

impl Default for PriorityWeights {
    fn default() -> Self {
        let by_kind = BTreeMap::from([
            (ZoneKind::Crosswalk, 3.0),
            (ZoneKind::TransitStop, 2.5),
            (ZoneKind::Intersection, 2.0),
            (ZoneKind::Plaza, 1.5),
            (ZoneKind::Sidewalk, 1.0),
            (ZoneKind::Passage, 1.0),
            (ZoneKind::ParkPath, 0.7),
            (ZoneKind::Courtyard, 0.5),
            (ZoneKind::Yard, 0.4),
        ]);
        let by_intensity = BTreeMap::from([
            (Intensity::High, 1.5),
            (Intensity::Medium, 1.0),
            (Intensity::Low, 0.6),
        ]);
        Self {
            by_kind,
            by_intensity,
        }
    }
}

impl PriorityWeights {
    /// Вес зоны: явный либо произведение весов вида и интенсивности.
    pub fn weight(&self, zone: &WalkZone) -> f64 {
        zone.priority.unwrap_or_else(|| {
            self.by_kind.get(&zone.kind).copied().unwrap_or(1.0)
                * self
                    .by_intensity
                    .get(&zone.intensity)
                    .copied()
                    .unwrap_or(1.0)
        })
    }
}

/// Параметры расчёта. Значения по умолчанию — допущения модели.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ModelParams {
    /// Высота точки цели над землёй для проверки линии визирования, м.
    pub target_height_m: f64,
    /// Рост человека для оценки пригодности к компьютерному зрению, м.
    pub person_height_m: f64,
    /// Минимальная высота силуэта для надёжного обнаружения, пиксели.
    pub min_person_px_reliable: f64,
    /// Минимальная высота силуэта для ухудшенного обнаружения, пиксели.
    pub min_person_px_degraded: f64,
    /// Число сторон многоугольника круга дальности.
    pub circle_segments: usize,
    /// Число лучей при построении полосы пригодности.
    pub cv_rays: usize,
    /// Телеметрия старше этого порога делает состояние камеры неизвестным, с.
    pub stale_telemetry_s: f64,
    /// Верхняя граница высоты для камер с неизвестной ориентацией, м.
    pub position_only_max_height_m: f64,
    /// Размер плитки пространственного разбиения, м.
    pub tile_size_m: f64,
    /// Площади меньше этого порога считаются нулевыми, м².
    pub area_epsilon_m2: f64,
    pub priority: PriorityWeights,
}

impl Default for ModelParams {
    fn default() -> Self {
        Self {
            target_height_m: 1.2,
            person_height_m: 1.7,
            min_person_px_reliable: 48.0,
            min_person_px_degraded: 24.0,
            circle_segments: 128,
            cv_rays: 96,
            stale_telemetry_s: 300.0,
            position_only_max_height_m: 15.0,
            tile_size_m: 100.0,
            area_epsilon_m2: 0.01,
            priority: PriorityWeights::default(),
        }
    }
}

impl ModelParams {
    /// Проверка параметров.
    pub fn validate(&self) -> Result<()> {
        let positive = [
            ("target_height_m", self.target_height_m),
            ("person_height_m", self.person_height_m),
            ("min_person_px_reliable", self.min_person_px_reliable),
            ("min_person_px_degraded", self.min_person_px_degraded),
            ("stale_telemetry_s", self.stale_telemetry_s),
            (
                "position_only_max_height_m",
                self.position_only_max_height_m,
            ),
            ("tile_size_m", self.tile_size_m),
            ("area_epsilon_m2", self.area_epsilon_m2),
        ];
        for (name, v) in positive {
            if !(v.is_finite() && v > 0.0) {
                return Err(CoverageError::InvalidParameter(format!("{name} = {v}")));
            }
        }
        if self.min_person_px_degraded > self.min_person_px_reliable {
            return Err(CoverageError::InvalidParameter(
                "degraded threshold must not exceed reliable threshold".into(),
            ));
        }
        if self.circle_segments < 16 || self.cv_rays < 8 {
            return Err(CoverageError::InvalidParameter(
                "too few circle segments or rays".into(),
            ));
        }
        if self
            .priority
            .by_kind
            .values()
            .chain(self.priority.by_intensity.values())
            .any(|w| !(w.is_finite() && *w >= 0.0))
        {
            return Err(CoverageError::InvalidParameter(
                "priority weights must be finite and non-negative".into(),
            ));
        }
        Ok(())
    }
}

/// Область из набора колец с проверкой и исправлением.
pub fn rings_region(rings: &Rings, context: &str) -> Result<Region> {
    let exterior = rings
        .first()
        .ok_or_else(|| CoverageError::DegeneratePolygon {
            context: context.to_string(),
        })?;
    let poly = geom::polygon_from_pairs(exterior, &rings[1..]);
    geom::sanitize_polygon(&poly, context)
}

/// Область из нескольких полигонов.
pub fn polygons_region(polys: &[Rings], context: &str) -> Result<Region> {
    let parts: Vec<Region> = polys
        .iter()
        .map(|r| rings_region(r, context))
        .collect::<Result<_>>()?;
    Ok(geom::union_all(parts.iter()))
}
