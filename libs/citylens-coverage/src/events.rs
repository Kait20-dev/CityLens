//! Динамические события и адаптер полигонов Visibility Engine.
//!
//! События меняют состояние инфраструктуры: статус камер, динамические маски
//! D(t), позу и конфигурацию. Маски в координатах кадра переносятся на землю
//! через гомографию камеры; если гомографии или геопривязки нет, геометрия
//! наблюдения камеры помечается неопределённой и её покрытие переходит из
//! подтверждённого в возможное.

use serde::{Deserialize, Serialize};

use crate::camera::{CameraConfig, CameraStatus, GeometryConfidence};
use crate::engine::{CoverageEngine, MaskProjection};
use crate::error::{CoverageError, Result};
use crate::geom;
use crate::model::rings_region;
use crate::state::{GroundMask, InfrastructureState, MaskEffect};

/// Сила засветки.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Severity {
    /// Наблюдение возможно с ухудшением.
    Partial,
    /// Наблюдение невозможно.
    Full,
}

/// Геометрия маски: в кадре (нормализованные координаты) или сразу на земле.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "space", rename_all = "snake_case")]
pub enum MaskGeometry {
    Image { polygons: Vec<Vec<[f64; 2]>> },
    Ground { polygons: Vec<Vec<Vec<[f64; 2]>>> },
}

/// Вид события.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum EventKind {
    CameraOffline,
    CameraRestored,
    /// Засветка части кадра.
    Glare {
        mask: MaskGeometry,
        severity: Severity,
    },
    /// Частичное перекрытие кадра (грязь, ветка, транспорт).
    PartialOcclusion {
        mask: MaskGeometry,
    },
    /// Кадр перекрыт полностью; камера в сети.
    FullOcclusion,
    /// Снятие всех динамических масок и перекрытий камеры.
    VisibilityCleared,
    /// Ухудшение качества по всему кадру (низкая освещённость, размытие).
    Degraded,
    /// Смена ракурса. `confirmed = false`: сдвиг обнаружен, новая поза не измерена.
    ViewChange {
        #[serde(default)]
        azimuth_deg: Option<f64>,
        #[serde(default)]
        tilt_deg: Option<f64>,
        confirmed: bool,
    },
    /// Сообщение телеметрии (обновляет время и статус).
    Heartbeat {
        status: CameraStatus,
    },
    /// Телеметрия перестала поступать (маркер для сценариев; само устаревание
    /// определяется по времени последнего сообщения).
    TelemetryLost,
    /// Новая конфигурация камеры (версия геометрии обязана вырасти).
    ConfigChange {
        config: Box<CameraConfig>,
    },
}

/// Событие на временной шкале.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Event {
    pub id: String,
    pub time_s: f64,
    pub camera_id: String,
    #[serde(flatten)]
    pub kind: EventKind,
    #[serde(default)]
    pub note: String,
}

fn ground_mask(
    engine: &CoverageEngine,
    cfg: &CameraConfig,
    mask: &MaskGeometry,
) -> std::result::Result<geom::Region, String> {
    match mask {
        MaskGeometry::Image { polygons } => match engine.project_mask(cfg, polygons) {
            MaskProjection::Ground(r) => Ok(r),
            MaskProjection::Unavailable(reason) => Err(reason),
        },
        MaskGeometry::Ground { polygons } => {
            let parts: Vec<geom::Region> = polygons
                .iter()
                .map(|r| rings_region(r, "ground mask"))
                .collect::<Result<_>>()
                .map_err(|e| e.to_string())?;
            Ok(geom::union_all(parts.iter()))
        }
    }
}

/// Применяет событие к состоянию.
pub fn apply_event(
    engine: &CoverageEngine,
    state: &mut InfrastructureState,
    event: &Event,
) -> Result<()> {
    let cfg = state
        .camera(&event.camera_id)
        .cloned()
        .ok_or_else(|| CoverageError::UnknownId {
            kind: "camera",
            id: event.camera_id.clone(),
        })?;
    state.time_s = state.time_s.max(event.time_s);
    let rt = state
        .runtime_mut(&event.camera_id)
        .ok_or_else(|| CoverageError::UnknownId {
            kind: "camera runtime",
            id: event.camera_id.clone(),
        })?;
    let stamp = |rt: &mut crate::state::CameraRuntime| rt.last_telemetry_s = Some(event.time_s);
    match &event.kind {
        EventKind::CameraOffline => {
            rt.reported_status = CameraStatus::Offline;
            stamp(rt);
        }
        EventKind::CameraRestored => {
            rt.reported_status = CameraStatus::Online;
            rt.fully_blocked = false;
            stamp(rt);
        }
        EventKind::Heartbeat { status } => {
            rt.reported_status = *status;
            stamp(rt);
        }
        // Мониторинг сообщает о потере связи: состояние неизвестно (не «отключена»),
        // пока не придёт новый сигнал. Без этого события неизвестность наступает
        // по устареванию телеметрии (`stale_telemetry_s`).
        EventKind::TelemetryLost => {
            if rt.reported_status != CameraStatus::Offline {
                rt.reported_status = CameraStatus::Unknown;
            }
        }
        EventKind::Degraded => {
            rt.reported_status = CameraStatus::Degraded;
            stamp(rt);
        }
        EventKind::FullOcclusion => {
            rt.fully_blocked = true;
            stamp(rt);
        }
        EventKind::VisibilityCleared => {
            rt.masks.clear();
            rt.fully_blocked = false;
            if rt
                .geometry_uncertain
                .as_deref()
                .is_some_and(|r| r.starts_with("mask"))
            {
                rt.geometry_uncertain = None;
            }
            if rt.reported_status == CameraStatus::Degraded {
                rt.reported_status = CameraStatus::Online;
            }
            stamp(rt);
        }
        EventKind::Glare { mask, severity } => {
            let effect = match severity {
                Severity::Partial => MaskEffect::Degraded,
                Severity::Full => MaskEffect::Blind,
            };
            match ground_mask(engine, &cfg, mask) {
                Ok(region) => rt.masks.push(GroundMask {
                    id: event.id.clone(),
                    reason: "glare".into(),
                    effect,
                    region,
                }),
                Err(reason) => rt.geometry_uncertain = Some(format!("mask not placed: {reason}")),
            }
            stamp(rt);
        }
        EventKind::PartialOcclusion { mask } => {
            match ground_mask(engine, &cfg, mask) {
                Ok(region) => rt.masks.push(GroundMask {
                    id: event.id.clone(),
                    reason: "occlusion".into(),
                    effect: MaskEffect::Blind,
                    region,
                }),
                Err(reason) => rt.geometry_uncertain = Some(format!("mask not placed: {reason}")),
            }
            stamp(rt);
        }
        EventKind::ViewChange {
            azimuth_deg,
            tilt_deg,
            confirmed,
        } => {
            stamp(rt);
            // Старые маски относятся к прежнему ракурсу.
            rt.masks.clear();
            let cam =
                state
                    .camera_mut(&event.camera_id)
                    .ok_or_else(|| CoverageError::UnknownId {
                        kind: "camera",
                        id: event.camera_id.clone(),
                    })?;
            if *confirmed {
                if let Some(a) = azimuth_deg {
                    cam.azimuth_deg = Some(*a);
                }
                if let Some(t) = tilt_deg {
                    cam.tilt_deg = Some(*t);
                }
                // Подтверждённое измерение возвращает камере известную позу.
                if cam.pose().is_some() {
                    cam.geometry = GeometryConfidence::Surveyed;
                }
                cam.geometry_version += 1;
            } else {
                // Ориентация неизвестна до повторной калибровки: остаётся только
                // верхняя оценка по месту установки.
                cam.geometry = GeometryConfidence::PositionOnly;
                cam.geometry_version += 1;
            }
        }
        EventKind::ConfigChange { config } => {
            if config.id != event.camera_id {
                return Err(CoverageError::InvalidCamera {
                    camera_id: event.camera_id.clone(),
                    reason: "config change targets another camera".into(),
                });
            }
            if config.geometry_version <= cfg.geometry_version {
                return Err(CoverageError::InvalidCamera {
                    camera_id: event.camera_id.clone(),
                    reason: "geometry version must increase".into(),
                });
            }
            config.validate(engine.params().target_height_m)?;
            stamp(rt);
            rt.masks.clear();
            let cam =
                state
                    .camera_mut(&event.camera_id)
                    .ok_or_else(|| CoverageError::UnknownId {
                        kind: "camera",
                        id: event.camera_id.clone(),
                    })?;
            *cam = (**config).clone();
        }
    }
    Ok(())
}

/// Состояние на момент `t`: применяются события с `time_s ≤ t` по порядку.
pub fn state_at(
    engine: &CoverageEngine,
    base: &InfrastructureState,
    events: &[Event],
    t: f64,
) -> Result<InfrastructureState> {
    let mut sorted: Vec<&Event> = events.iter().filter(|e| e.time_s <= t).collect();
    sorted.sort_by(|a, b| a.time_s.total_cmp(&b.time_s));
    let mut state = base.clone();
    for e in sorted {
        apply_event(engine, &mut state, e)?;
    }
    state.time_s = t.max(base.time_s);
    Ok(state)
}

/// Отчёт Visibility Engine по контракту `visibility.schema.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct VisibilityReport {
    pub camera_id: String,
    pub timestamp: String,
    pub status: String,
    pub coverage: Option<f64>,
    pub issues: Vec<String>,
    pub blind_zones: Vec<Vec<NormalizedPoint>>,
}

/// Точка в нормализованных координатах кадра.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct NormalizedPoint {
    pub x: f64,
    pub y: f64,
}

/// Итог применения отчёта Visibility.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "outcome", rename_all = "snake_case")]
pub enum AdapterOutcome {
    /// Маски перенесены на землю.
    Applied { mask_area_m2: f64 },
    /// Статус применён, масок нет.
    StatusOnly,
    /// Маски нельзя разместить на карте: покрытие камеры стало неопределённым.
    Uncertain { reason: String },
}

/// Адаптер: превращает отчёт Visibility Engine в события и применяет их.
///
/// Соответствие статусов: `healthy` — в сети, маски снимаются; `degraded` —
/// маски `blind_zones` становятся слепыми областями, а при `low_light` или
/// `blur` без масок кадр считается ухудшенным целиком; `blind` — полное
/// перекрытие; `offline` — отключение; `unknown` — статус неизвестен.
pub fn apply_visibility_report(
    engine: &CoverageEngine,
    state: &mut InfrastructureState,
    report: &VisibilityReport,
    time_s: f64,
) -> Result<AdapterOutcome> {
    let id = |suffix: &str| {
        format!(
            "visibility:{}:{}:{suffix}",
            report.camera_id, report.timestamp
        )
    };
    let ev = |kind: EventKind, suffix: &str| Event {
        id: id(suffix),
        time_s,
        camera_id: report.camera_id.clone(),
        kind,
        note: "Visibility Engine".into(),
    };
    apply_event(engine, state, &ev(EventKind::VisibilityCleared, "clear"))?;
    match report.status.as_str() {
        "healthy" => {
            let online = EventKind::Heartbeat {
                status: CameraStatus::Online,
            };
            apply_event(engine, state, &ev(online, "healthy"))?;
            Ok(AdapterOutcome::StatusOnly)
        }
        "offline" => {
            apply_event(engine, state, &ev(EventKind::CameraOffline, "offline"))?;
            Ok(AdapterOutcome::StatusOnly)
        }
        "unknown" => {
            apply_event(
                engine,
                state,
                &ev(
                    EventKind::Heartbeat {
                        status: CameraStatus::Unknown,
                    },
                    "unknown",
                ),
            )?;
            Ok(AdapterOutcome::StatusOnly)
        }
        "blind" => {
            apply_event(engine, state, &ev(EventKind::FullOcclusion, "blind"))?;
            Ok(AdapterOutcome::StatusOnly)
        }
        "degraded" => {
            if report.blind_zones.is_empty() {
                apply_event(engine, state, &ev(EventKind::Degraded, "degraded"))?;
                return Ok(AdapterOutcome::StatusOnly);
            }
            let polygons: Vec<Vec<[f64; 2]>> = report
                .blind_zones
                .iter()
                .map(|z| z.iter().map(|p| [p.x, p.y]).collect())
                .collect();
            apply_event(
                engine,
                state,
                &ev(
                    EventKind::PartialOcclusion {
                        mask: MaskGeometry::Image { polygons },
                    },
                    "mask",
                ),
            )?;
            let rt =
                state
                    .runtime
                    .get(&report.camera_id)
                    .ok_or_else(|| CoverageError::UnknownId {
                        kind: "camera",
                        id: report.camera_id.clone(),
                    })?;
            match &rt.geometry_uncertain {
                Some(reason) => Ok(AdapterOutcome::Uncertain {
                    reason: reason.clone(),
                }),
                None => Ok(AdapterOutcome::Applied {
                    mask_area_m2: rt.masks.iter().map(|m| geom::area(&m.region)).sum(),
                }),
            }
        }
        other => Err(CoverageError::InvalidParameter(format!(
            "unknown visibility status {other}"
        ))),
    }
}
