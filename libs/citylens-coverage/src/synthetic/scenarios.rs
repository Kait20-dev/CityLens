//! Демонстрационные сценарии и временная последовательность событий.
//! Все события синтетические.

use serde::Serialize;

use crate::camera::CameraStatus;
use crate::engine::CoverageEngine;
use crate::error::Result;
use crate::events::{state_at, Event, EventKind, MaskGeometry, Severity};
use crate::export::ScenarioInfo;
use crate::model::District;
use crate::state::InfrastructureState;

/// Сценарий: набор событий и момент оценки.
#[derive(Debug, Clone, Serialize)]
pub struct Scenario {
    pub id: String,
    pub title: String,
    pub description: String,
    pub eval_time_s: f64,
    pub events: Vec<Event>,
}

impl Scenario {
    /// Состояние инфраструктуры в момент оценки сценария.
    pub fn state(
        &self,
        engine: &CoverageEngine,
        base: &InfrastructureState,
    ) -> Result<InfrastructureState> {
        let mut s = state_at(engine, base, &self.events, self.eval_time_s)?;
        s.label = self.id.clone();
        Ok(s)
    }

    /// Описание для экспорта.
    pub fn info(&self) -> ScenarioInfo<'_> {
        ScenarioInfo {
            id: &self.id,
            title: &self.title,
            description: &self.description,
            eval_time_s: self.eval_time_s,
            events: &self.events,
        }
    }
}

/// Моменты кадров временной последовательности, с.
pub const TIMELINE_STEP_S: f64 = 60.0;
pub const TIMELINE_END_S: f64 = 600.0;

/// Кадр временной последовательности в момент `t`.
pub fn timeline_frame(t: f64, events: &[Event]) -> Scenario {
    let now: Vec<&Event> = events
        .iter()
        .filter(|e| e.time_s > t - TIMELINE_STEP_S && e.time_s <= t && e.note != "heartbeat")
        .collect();
    let what = if now.is_empty() {
        "без новых событий".to_string()
    } else {
        now.iter()
            .map(|e| format!("{}: {}", e.camera_id, e.note))
            .collect::<Vec<_>>()
            .join("; ")
    };
    Scenario {
        id: format!("t{:04}", t as u32),
        title: format!("Хронология, t = {} с", t as u32),
        description: what,
        eval_time_s: t,
        events: events.iter().filter(|e| e.time_s <= t).cloned().collect(),
    }
}

fn ev(id: &str, t: f64, cam: &str, kind: EventKind, note: &str) -> Event {
    Event {
        id: id.to_string(),
        time_s: t,
        camera_id: cam.to_string(),
        kind,
        note: note.to_string(),
    }
}

fn heartbeats(district: &District, t: f64, except: &[&str]) -> Vec<Event> {
    district
        .cameras
        .iter()
        .filter(|c| !except.contains(&c.id.as_str()) && c.id != "CAM-27")
        .map(|c| {
            ev(
                &format!("hb-{}-{t}", c.id),
                t,
                &c.id,
                EventKind::Heartbeat {
                    status: CameraStatus::Online,
                },
                "heartbeat",
            )
        })
        .collect()
}

/// Камера с наибольшей взвешенной потерей покрытия при отказе (N−1 анализ
/// исходного состояния; проверяется тестом `scenario_cameras_match_analysis`).
pub const HIGH_UNIQUE_CAMERA: &str = "CAM-01";
/// Камера, от которой зависит большая часть покрытия квартала B4.
pub const CRITICAL_BLOCK_CAMERA: &str = "CAM-16";
/// Камера площади, область которой полностью резервируется другими.
pub const FULLY_REDUNDANT_CAMERA: &str = "CAM-09";
/// Камера с засветкой на закате.
pub const GLARE_CAMERA: &str = "CAM-19";
/// Группа питания для сценария группового отказа.
pub const FAILURE_GROUP: &str = "PWR-MARKET";

fn glare_masks() -> (MaskGeometry, MaskGeometry) {
    (
        MaskGeometry::Image {
            polygons: vec![vec![[0.42, 0.30], [1.0, 0.30], [1.0, 0.78], [0.42, 0.78]]],
        },
        MaskGeometry::Image {
            polygons: vec![vec![[0.0, 0.45], [0.42, 0.45], [0.42, 0.85], [0.0, 0.85]]],
        },
    )
}

/// Шесть обязательных сценариев.
pub fn demo_scenarios(district: &District) -> Vec<Scenario> {
    let group: Vec<String> = district
        .cameras
        .iter()
        .filter(|c| c.group.as_deref() == Some(FAILURE_GROUP))
        .map(|c| c.id.clone())
        .collect();
    let (full, partial) = glare_masks();
    let lost = ["CAM-18", "CAM-19", "CAM-41", "CAM-42", "CAM-22", "CAM-24"];
    let mut s6 = heartbeats(district, 880.0, &lost);
    s6.push(ev(
        "s6-shift",
        870.0,
        "CAM-20",
        EventKind::ViewChange {
            azimuth_deg: None,
            tilt_deg: None,
            confirmed: false,
        },
        "Visibility обнаружил сдвиг ракурса; новая поза не измерена",
    ));
    s6.push(ev(
        "s6-mask-unplaced",
        875.0,
        "CAM-28",
        EventKind::PartialOcclusion {
            mask: MaskGeometry::Image {
                polygons: vec![vec![[0.5, 0.5], [0.9, 0.5], [0.9, 0.95], [0.5, 0.95]]],
            },
        },
        "маска есть, но у камеры нет геопривязки наземной плоскости",
    ));
    vec![
        Scenario {
            id: "s1-normal".into(),
            title: "1. Нормальная работа инфраструктуры".into(),
            description: "Исходное состояние: все камеры с измеренной позой в сети; в квартале B5 и дворе B9 сведения неполны по построению.".into(),
            eval_time_s: 0.0,
            events: Vec::new(),
        },
        Scenario {
            id: "s2-unique-offline".into(),
            title: "2. Отключение камеры с высоким уникальным вкладом".into(),
            description: format!("{HIGH_UNIQUE_CAMERA} — единственный источник наблюдения перекрёстка Переулок/Проспект и трёх пешеходных переходов; наибольшая взвешенная потеря при отказе."),
            eval_time_s: 60.0,
            events: vec![ev("s2", 30.0, HIGH_UNIQUE_CAMERA, EventKind::CameraOffline, "отключение питания мачты")],
        },
        Scenario {
            id: "s3-redundant-offline".into(),
            title: "3. Отключение камеры с полным резервированием".into(),
            description: format!("{FULLY_REDUNDANT_CAMERA} на площади: её область видят соседние камеры."),
            eval_time_s: 60.0,
            events: vec![ev("s3", 30.0, FULLY_REDUNDANT_CAMERA, EventKind::CameraOffline, "плановое обслуживание")],
        },
        Scenario {
            id: "s4-glare".into(),
            title: "4. Частичная засветка области наблюдения".into(),
            description: format!("Закатное солнце в кадре {GLARE_CAMERA}: полная засветка части кадра и ухудшение соседней части."),
            eval_time_s: 60.0,
            events: vec![
                ev("s4-full", 30.0, GLARE_CAMERA, EventKind::Glare { mask: full, severity: Severity::Full }, "засветка"),
                ev("s4-partial", 30.0, GLARE_CAMERA, EventKind::Glare { mask: partial, severity: Severity::Partial }, "блики"),
            ],
        },
        Scenario {
            id: "s5-group-failure".into(),
            title: "5. Одновременный отказ группы камер".into(),
            description: format!("Отказ линии питания {FAILURE_GROUP}: {}.", group.join(", ")),
            eval_time_s: 60.0,
            events: group
                .iter()
                .map(|id| ev(&format!("s5-{id}"), 30.0, id, EventKind::CameraOffline, "отказ линии питания"))
                .collect(),
        },
        Scenario {
            id: "s6-incomplete".into(),
            title: "6. Неполные сведения о состоянии инфраструктуры".into(),
            description: format!("Телеметрия камер {} перестала поступать; у CAM-20 не подтверждён ракурс; маску CAM-28 нельзя геопривязать. Неизвестное не считается слепым.", lost.join(", ")),
            eval_time_s: 900.0,
            events: s6,
        },
    ]
}

/// Временная последовательность для автоматической демонстрации (10 минут).
pub fn demo_timeline(district: &District) -> Vec<Event> {
    let (full, partial) = glare_masks();
    let mut out = Vec::new();
    for k in 0..=10 {
        let t = k as f64 * 60.0;
        // Отключённая камера и камеры без связи сигналов не присылают.
        let mut except: Vec<&str> = Vec::new();
        if (240.0..=420.0).contains(&t) {
            except.extend(["CAM-22", "CAM-24", "CAM-37"]);
        }
        if t > 120.0 && t < 330.0 {
            except.push(CRITICAL_BLOCK_CAMERA);
        }
        out.extend(heartbeats(district, t, &except));
    }
    let o = |id: &str, t: f64, cam: &str, kind: EventKind, note: &str| ev(id, t, cam, kind, note);
    out.extend([
        o(
            "t-glare-full",
            60.0,
            GLARE_CAMERA,
            EventKind::Glare {
                mask: full,
                severity: Severity::Full,
            },
            "засветка",
        ),
        o(
            "t-glare-partial",
            60.0,
            GLARE_CAMERA,
            EventKind::Glare {
                mask: partial,
                severity: Severity::Partial,
            },
            "блики",
        ),
        o(
            "t-offline-16",
            120.0,
            CRITICAL_BLOCK_CAMERA,
            EventKind::CameraOffline,
            "отказ мачты у развязки",
        ),
        o(
            "t-truck",
            180.0,
            "CAM-04",
            EventKind::PartialOcclusion {
                mask: MaskGeometry::Image {
                    polygons: vec![vec![[0.15, 0.35], [0.6, 0.35], [0.6, 1.0], [0.15, 1.0]]],
                },
            },
            "грузовик закрыл часть кадра",
        ),
        o(
            "t-truck-gone",
            300.0,
            "CAM-04",
            EventKind::VisibilityCleared,
            "перекрытие снято",
        ),
        o(
            "t-restore-16",
            330.0,
            CRITICAL_BLOCK_CAMERA,
            EventKind::CameraRestored,
            "восстановление",
        ),
        o(
            "t-glare-end",
            420.0,
            GLARE_CAMERA,
            EventKind::VisibilityCleared,
            "солнце ушло",
        ),
        o(
            "t-lost-22",
            300.0,
            "CAM-22",
            EventKind::TelemetryLost,
            "связь с камерой потеряна",
        ),
        o(
            "t-lost-24",
            300.0,
            "CAM-24",
            EventKind::TelemetryLost,
            "связь с камерой потеряна",
        ),
        o(
            "t-lost-37",
            300.0,
            "CAM-37",
            EventKind::TelemetryLost,
            "связь с камерой потеряна",
        ),
        o(
            "t-blocked",
            450.0,
            "CAM-34",
            EventKind::FullOcclusion,
            "объектив закрыт",
        ),
        o(
            "t-shift",
            480.0,
            "CAM-21",
            EventKind::ViewChange {
                azimuth_deg: None,
                tilt_deg: None,
                confirmed: false,
            },
            "сдвиг ракурса обнаружен",
        ),
        o(
            "t-recal",
            540.0,
            "CAM-21",
            EventKind::ViewChange {
                azimuth_deg: Some(205.0),
                tilt_deg: Some(9.0),
                confirmed: true,
            },
            "ракурс измерен повторно",
        ),
        o(
            "t-unblock",
            570.0,
            "CAM-34",
            EventKind::VisibilityCleared,
            "объектив очищен",
        ),
    ]);
    out.sort_by(|a, b| a.time_s.total_cmp(&b.time_s));
    out
}
