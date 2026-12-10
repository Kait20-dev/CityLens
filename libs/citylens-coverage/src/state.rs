//! Динамическое состояние инфраструктуры в момент времени t.

use std::collections::BTreeMap;
use std::hash::{Hash, Hasher};

use serde::{Deserialize, Serialize};

use crate::camera::{CameraConfig, CameraStatus};
use crate::geom::Region;

/// Как динамическая маска влияет на наблюдение.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MaskEffect {
    /// Наблюдение в области невозможно (полная засветка, перекрытие).
    Blind,
    /// Наблюдение возможно с ухудшенным качеством (частичная засветка).
    Degraded,
}

/// Динамическая маска плохой видимости на земле: часть D(t).
#[derive(Debug, Clone, PartialEq)]
pub struct GroundMask {
    pub id: String,
    pub reason: String,
    pub effect: MaskEffect,
    pub region: Region,
}

/// Состояние камеры в момент времени.
#[derive(Debug, Clone, PartialEq)]
pub struct CameraRuntime {
    /// Статус из последнего сообщения.
    pub reported_status: CameraStatus,
    /// Время последней телеметрии, с.
    pub last_telemetry_s: Option<f64>,
    pub masks: Vec<GroundMask>,
    /// Камера работает, но кадр полностью перекрыт.
    pub fully_blocked: bool,
    /// Причина, по которой фактическая геометрия наблюдения неизвестна
    /// (неподтверждённая смена ракурса, маска без геопривязки).
    pub geometry_uncertain: Option<String>,
}

impl CameraRuntime {
    /// Начальное состояние из конфигурации.
    pub fn from_config(cfg: &CameraConfig) -> Self {
        Self {
            reported_status: cfg.status,
            last_telemetry_s: cfg.last_telemetry_s,
            masks: Vec::new(),
            fully_blocked: false,
            geometry_uncertain: None,
        }
    }

    /// Эффективный статус с учётом устаревания телеметрии. Устаревшая
    /// телеметрия переводит работающую камеру в «неизвестно», но не в
    /// «отключена»: отсутствие данных не подтверждает отказ. Подтверждённое
    /// отключение сохраняется до события восстановления.
    pub fn effective_status(&self, now_s: f64, stale_after_s: f64) -> CameraStatus {
        match self.reported_status {
            CameraStatus::Offline => CameraStatus::Offline,
            CameraStatus::Unknown => CameraStatus::Unknown,
            s => match self.last_telemetry_s {
                Some(t) if now_s - t <= stale_after_s => s,
                _ => CameraStatus::Unknown,
            },
        }
    }
}

/// Состояние всей инфраструктуры: конфигурации и динамика камер.
#[derive(Debug, Clone)]
pub struct InfrastructureState {
    pub time_s: f64,
    pub label: String,
    pub cameras: Vec<CameraConfig>,
    pub runtime: BTreeMap<String, CameraRuntime>,
}

impl InfrastructureState {
    /// Начальное состояние района.
    pub fn initial(cameras: &[CameraConfig]) -> Self {
        Self {
            time_s: 0.0,
            label: "baseline".into(),
            cameras: cameras.to_vec(),
            runtime: cameras
                .iter()
                .map(|c| (c.id.clone(), CameraRuntime::from_config(c)))
                .collect(),
        }
    }

    pub fn camera(&self, id: &str) -> Option<&CameraConfig> {
        self.cameras.iter().find(|c| c.id == id)
    }

    pub fn camera_mut(&mut self, id: &str) -> Option<&mut CameraConfig> {
        self.cameras.iter_mut().find(|c| c.id == id)
    }

    pub fn runtime_mut(&mut self, id: &str) -> Option<&mut CameraRuntime> {
        self.runtime.get_mut(id)
    }

    /// Копия состояния с подтверждённым отключением камер.
    pub fn with_offline(&self, ids: &[&str]) -> Self {
        let mut next = self.clone();
        for id in ids {
            if let Some(rt) = next.runtime.get_mut(*id) {
                rt.reported_status = CameraStatus::Offline;
            }
        }
        next
    }
}

/// Хеш области по битам координат (для ключей кешей).
pub fn hash_region<H: Hasher>(region: &Region, state: &mut H) {
    for poly in &region.0 {
        for ring in std::iter::once(poly.exterior()).chain(poly.interiors()) {
            ring.0.len().hash(state);
            for c in &ring.0 {
                c.x.to_bits().hash(state);
                c.y.to_bits().hash(state);
            }
        }
    }
}
