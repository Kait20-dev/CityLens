//! CityLens Geospatial Coverage Engine.
//!
//! Алгоритмический расчёт покрытия городской территории камерами
//! видеонаблюдения: поле зрения на земле, 2.5D-препятствия, CV-пригодная
//! область, события и маски видимости, неопределённость, слепые зоны,
//! резервирование и критичность камер. Подробности — в `README.md` и
//! `docs/` этой библиотеки.
//!
//! Модули:
//! * [`model`], [`camera`], [`state`], [`events`] — входные данные и состояние;
//! * [`crs`], [`geom`], [`projection`], [`obstacles`] — геометрия;
//! * [`engine`], [`tiles`], [`analysis`] — расчёт покрытия;
//! * [`criticality`], [`optimize`] — критичность и размещение;
//! * [`export`], [`raster`] — экспорт и растровое сравнение;
//! * [`synthetic`] — синтетический демонстрационный район.

pub mod analysis;
pub mod camera;
pub mod criticality;
pub mod crs;
pub mod engine;
pub mod error;
pub mod events;
pub mod export;
pub mod geom;
pub mod model;
pub mod obstacles;
pub mod optimize;
pub mod projection;
pub mod raster;
pub mod state;
pub mod synthetic;
pub mod tiles;

pub use analysis::{evaluate, Analysis};
pub use engine::CoverageEngine;
pub use error::{CoverageError, Result};
pub use model::{District, ModelParams};
pub use state::InfrastructureState;
