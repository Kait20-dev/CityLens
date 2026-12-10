//! Ядро: подготовка района, кеш номинальной геометрии камер и расчёт
//! фактических областей наблюдения по состоянию инфраструктуры.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, Mutex};

use geo::{BoundingRect, Buffer, Coord, MultiPolygon, Rect};
use serde::Serialize;

use crate::camera::{
    external_image_to_ground, CameraConfig, CameraPose, CameraStatus, GeometryConfidence,
    PinholeCamera,
};
use crate::crs::LocalFrame;
use crate::error::{CoverageError, Result};
use crate::geom::{self, Region};
use crate::model::{polygons_region, rings_region, District, ModelParams, ZoneKind};
use crate::obstacles::ObstacleIndex;
use crate::projection::ImageToGround;
use crate::state::{hash_region, CameraRuntime, InfrastructureState, MaskEffect};

/// Подготовленная пешеходная зона.
#[derive(Debug, Clone)]
pub struct PreparedZone {
    pub id: String,
    pub name: String,
    pub kind: ZoneKind,
    pub block_id: Option<String>,
    pub weight: f64,
    pub region: Region,
    pub area_m2: f64,
    pub bbox: Rect<f64>,
}

/// Подготовленный квартал.
#[derive(Debug, Clone)]
pub struct PreparedBlock {
    pub id: String,
    pub name: String,
    pub profile: String,
    pub region: Region,
    pub zone_indices: Vec<usize>,
}

/// Плитка пространственного разбиения.
#[derive(Debug, Clone)]
pub struct Tile {
    pub rect: Rect<f64>,
    pub study: Region,
    pub study_area_m2: f64,
    /// Части зон в плитке: (индекс зоны, область).
    pub zones: Vec<(usize, Region)>,
    /// Участки неполного реестра в плитке (∩ S).
    pub gaps: Region,
}

/// Способ, которым определена граница покрытия камеры.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EnvelopeKind {
    /// Поза измерена: нижняя и верхняя оценки совпадают.
    Exact,
    /// Поза приближённая: пересечение и объединение вариантов позы.
    Approximate,
    /// Известно только место: верхняя оценка — круг дальности минус тени.
    PositionOnly,
    /// Место неизвестно: верхняя оценка — область возможного размещения ⊕ дальность.
    Unlocated,
}

/// Номинальная геометрия камеры при центральной позе (для визуализации и статистики).
#[derive(Debug, Clone)]
pub struct NominalGeometry {
    pub pose: CameraPose,
    /// F — геометрическое поле зрения на земле в пределах дальности.
    pub footprint: Region,
    /// Часть F, пригодная для CV (порог ухудшенного обнаружения).
    pub cv_usable: Region,
    /// Часть F с надёжным обнаружением.
    pub cv_reliable: Region,
    /// O — закрытое препятствиями внутри F.
    pub occluded: Region,
    /// Статическая маска плохой видимости на земле.
    pub static_mask: Region,
    /// G = (F_cv \ O \ M), без ограничения территорией S.
    pub usable_all: Region,
}

/// Нижняя и верхняя оценки номинального покрытия камеры (∩ S).
#[derive(Debug, Clone)]
pub struct CameraEnvelope {
    pub camera_id: String,
    pub kind: EnvelopeKind,
    pub nominal: Option<NominalGeometry>,
    pub min_reliable: Region,
    pub min_usable: Region,
    pub max_usable: Region,
    pub mapping: Option<ImageToGround>,
    pub notes: Vec<String>,
    pub fingerprint: u64,
}

/// Фактические области камеры в момент времени (∩ S).
#[derive(Debug, Clone)]
pub struct CameraActual {
    pub camera_id: String,
    pub status: CameraStatus,
    pub reliable: Region,
    pub usable: Region,
    pub possible: Region,
    /// Номинальное покрытие, потерянное из-за динамических масок «слепо».
    pub dynamic_blind: Region,
    /// Номинальное покрытие под масками ухудшения.
    pub dynamic_degraded: Region,
    pub envelope: Arc<CameraEnvelope>,
    pub fully_blocked: bool,
    pub geometry_uncertain: Option<String>,
    /// Ключ входных данных для инкрементального пересчёта.
    pub state_key: u64,
}

/// Результат переноса маски изображения на землю.
#[derive(Debug, Clone)]
pub enum MaskProjection {
    Ground(Region),
    /// Перенос невозможен: нет гомографии или геопривязки.
    Unavailable(String),
}

/// Ядро расчёта покрытия.
pub struct CoverageEngine {
    district: District,
    params: ModelParams,
    frame: LocalFrame,
    obstacles: ObstacleIndex,
    study: Region,
    study_area_m2: f64,
    zones: Vec<PreparedZone>,
    blocks: Vec<PreparedBlock>,
    tiles: Vec<Tile>,
    gaps: Region,
    envelope_cache: Mutex<HashMap<u64, Arc<CameraEnvelope>>>,
}

impl std::fmt::Debug for CoverageEngine {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("CoverageEngine")
            .field("district", &self.district.id)
            .field("zones", &self.zones.len())
            .field("tiles", &self.tiles.len())
            .finish()
    }
}

#[derive(Serialize)]
struct GeometryFingerprint<'a> {
    position: Option<[f64; 2]>,
    height_m: Option<f64>,
    azimuth_deg: Option<f64>,
    tilt_deg: Option<f64>,
    hfov_deg: f64,
    vfov_deg: f64,
    resolution: [u32; 2],
    max_range_m: f64,
    geometry: &'a GeometryConfidence,
    ground_mapping: &'a Option<crate::camera::GroundMappingConfig>,
    bad_visibility_mask: &'a [Vec<[f64; 2]>],
    prepared: &'a Option<crate::camera::PreparedCoverage>,
    geometry_version: u32,
}

fn fingerprint(cfg: &CameraConfig) -> u64 {
    let fp = GeometryFingerprint {
        position: cfg.position,
        height_m: cfg.height_m,
        azimuth_deg: cfg.azimuth_deg,
        tilt_deg: cfg.tilt_deg,
        hfov_deg: cfg.hfov_deg,
        vfov_deg: cfg.vfov_deg,
        resolution: cfg.resolution,
        max_range_m: cfg.max_range_m,
        geometry: &cfg.geometry,
        ground_mapping: &cfg.ground_mapping,
        bad_visibility_mask: &cfg.bad_visibility_mask,
        prepared: &cfg.prepared_coverage,
        geometry_version: cfg.geometry_version,
    };
    let text = serde_json::to_string(&fp).unwrap_or_default();
    let mut h = DefaultHasher::new();
    cfg.id.hash(&mut h);
    text.hash(&mut h);
    h.finish()
}

impl CoverageEngine {
    /// Проверяет согласованность района и строит статические кеши.
    pub fn new(district: District, params: ModelParams) -> Result<Self> {
        params.validate()?;
        let frame = LocalFrame::new(district.anchor.clone())?;
        check_unique_ids(&district)?;
        let obstacles = ObstacleIndex::new(&district.obstacles)?;

        let mut zones = Vec::with_capacity(district.zones.len());
        for z in &district.zones {
            let region = polygons_region(&z.polygons, &format!("zone {}", z.id))?;
            let bbox = region
                .bounding_rect()
                .ok_or_else(|| CoverageError::DegeneratePolygon {
                    context: format!("zone {}", z.id),
                })?;
            zones.push(PreparedZone {
                id: z.id.clone(),
                name: z.name.clone(),
                kind: z.kind,
                block_id: z.block_id.clone(),
                weight: params.priority.weight(z),
                area_m2: geom::area(&region),
                region,
                bbox,
            });
        }
        check_zones(&zones, &obstacles, params.area_epsilon_m2)?;
        let study = geom::union_all(zones.iter().map(|z| &z.region));
        let study_area_m2 = geom::area(&study);

        let mut blocks = Vec::with_capacity(district.blocks.len());
        for b in &district.blocks {
            let region = rings_region(&b.rings, &format!("block {}", b.id))?;
            let zone_indices = zones
                .iter()
                .enumerate()
                .filter(|(_, z)| z.block_id.as_deref() == Some(b.id.as_str()))
                .map(|(i, _)| i)
                .collect();
            blocks.push(PreparedBlock {
                id: b.id.clone(),
                name: b.name.clone(),
                profile: b.profile.clone(),
                region,
                zone_indices,
            });
        }
        for z in &zones {
            if let Some(bid) = &z.block_id {
                if !blocks.iter().any(|b| &b.id == bid) {
                    return Err(CoverageError::UnknownId {
                        kind: "block",
                        id: bid.clone(),
                    });
                }
            }
        }

        let gap_parts: Vec<Region> = district
            .registry
            .gaps
            .iter()
            .map(|g| rings_region(&g.rings, &format!("registry gap {}", g.id)))
            .collect::<Result<_>>()?;
        let gaps = geom::intersect(&geom::union_all(gap_parts.iter()), &study);

        for cam in &district.cameras {
            check_camera_position(cam, &district, &obstacles, &params)?;
        }

        let tiles = build_tiles(&district, &study, &zones, &gaps, params.tile_size_m);
        Ok(Self {
            district,
            params,
            frame,
            obstacles,
            study,
            study_area_m2,
            zones,
            blocks,
            tiles,
            gaps,
            envelope_cache: Mutex::new(HashMap::new()),
        })
    }

    pub fn district(&self) -> &District {
        &self.district
    }
    pub fn params(&self) -> &ModelParams {
        &self.params
    }
    pub fn frame(&self) -> &LocalFrame {
        &self.frame
    }
    pub fn obstacles(&self) -> &ObstacleIndex {
        &self.obstacles
    }
    pub fn study(&self) -> &Region {
        &self.study
    }
    pub fn study_area_m2(&self) -> f64 {
        self.study_area_m2
    }
    pub fn zones(&self) -> &[PreparedZone] {
        &self.zones
    }
    pub fn blocks(&self) -> &[PreparedBlock] {
        &self.blocks
    }
    pub fn tiles(&self) -> &[Tile] {
        &self.tiles
    }
    pub fn registry_gaps(&self) -> &Region {
        &self.gaps
    }

    /// Начальное состояние инфраструктуры района.
    pub fn initial_state(&self) -> InfrastructureState {
        InfrastructureState::initial(&self.district.cameras)
    }

    /// Номинальные оценки покрытия камеры (кешируются по геометрии конфигурации).
    pub fn envelope(&self, cfg: &CameraConfig) -> Result<Arc<CameraEnvelope>> {
        let key = fingerprint(cfg);
        if let Some(env) = self
            .envelope_cache
            .lock()
            .map_err(|_| CoverageError::InvalidParameter("envelope cache poisoned".into()))?
            .get(&key)
        {
            return Ok(env.clone());
        }
        cfg.validate(self.params.target_height_m)?;
        let env = Arc::new(self.compute_envelope(cfg, key)?);
        self.envelope_cache
            .lock()
            .map_err(|_| CoverageError::InvalidParameter("envelope cache poisoned".into()))?
            .insert(key, env.clone());
        Ok(env)
    }

    /// Число записей в кеше номинальной геометрии.
    pub fn cached_envelopes(&self) -> usize {
        self.envelope_cache.lock().map(|c| c.len()).unwrap_or(0)
    }

    fn compute_envelope(&self, cfg: &CameraConfig, key: u64) -> Result<CameraEnvelope> {
        let mut notes = Vec::new();
        let pose = cfg.pose();
        let kind = match (&cfg.geometry, cfg.position, pose) {
            (_, None, _) => EnvelopeKind::Unlocated,
            (GeometryConfidence::PositionOnly, Some(_), _) | (_, Some(_), None) => {
                EnvelopeKind::PositionOnly
            }
            (GeometryConfidence::Approximate { .. }, Some(_), Some(_)) => EnvelopeKind::Approximate,
            (GeometryConfidence::Surveyed, Some(_), Some(_)) => EnvelopeKind::Exact,
        };
        match kind {
            EnvelopeKind::Unlocated => {
                let scope = self
                    .district
                    .registry
                    .unlocated_scopes
                    .iter()
                    .find(|s| s.camera_id == cfg.id);
                let max_usable = match scope {
                    Some(s) => {
                        let region = rings_region(&s.rings, &format!("scope of {}", cfg.id))?;
                        let reach = region.buffer(cfg.max_range_m);
                        notes.push("position unknown: possible coverage = scope ⊕ range".into());
                        geom::intersect(&reach, &self.study)
                    }
                    None => {
                        notes.push(
                            "position unknown and no scope: possible coverage = whole study area"
                                .into(),
                        );
                        self.study.clone()
                    }
                };
                Ok(CameraEnvelope {
                    camera_id: cfg.id.clone(),
                    kind,
                    nominal: None,
                    min_reliable: geom::empty(),
                    min_usable: geom::empty(),
                    max_usable,
                    mapping: None,
                    notes,
                    fingerprint: key,
                })
            }
            EnvelopeKind::PositionOnly => {
                let p = cfg.position.unwrap_or_default();
                let c = Coord { x: p[0], y: p[1] };
                let disc = MultiPolygon::new(vec![geom::inscribed_circle(
                    c,
                    cfg.max_range_m,
                    self.params.circle_segments,
                )]);
                // Тени убывают с ростом высоты камеры, поэтому для верхней оценки
                // берётся наибольшая допустимая высота.
                let h = self.params.position_only_max_height_m;
                let occluded = self
                    .obstacles
                    .occlusion(c, h, self.params.target_height_m, &disc);
                let max_usable = geom::intersect(&geom::subtract(&disc, &occluded), &self.study);
                notes.push(
                    "orientation unknown: possible coverage = range disc minus shadows".into(),
                );
                Ok(CameraEnvelope {
                    camera_id: cfg.id.clone(),
                    kind,
                    nominal: None,
                    min_reliable: geom::empty(),
                    min_usable: geom::empty(),
                    max_usable,
                    mapping: None,
                    notes,
                    fingerprint: key,
                })
            }
            EnvelopeKind::Exact | EnvelopeKind::Approximate => {
                let center = pose.ok_or_else(|| CoverageError::InvalidCamera {
                    camera_id: cfg.id.clone(),
                    reason: "pose required".into(),
                })?;
                let nominal = self.nominal_geometry(cfg, center, &mut notes)?;
                let mapping = self.mapping_for(cfg, center, &mut notes);
                let reliable = geom::intersect(
                    &self.minus_masks(&nominal.cv_reliable, &nominal),
                    &self.study,
                );
                let usable = geom::intersect(&nominal.usable_all, &self.study);
                let (min_reliable, min_usable, max_usable) = if kind == EnvelopeKind::Approximate {
                    let variants = pose_variants(cfg, center, self.params.target_height_m);
                    let mut min_r = reliable.clone();
                    let mut min_u = usable.clone();
                    let mut max_parts = vec![usable.clone()];
                    for v in variants {
                        let mut scratch = Vec::new();
                        let g = self.nominal_geometry(cfg, v, &mut scratch)?;
                        let r = geom::intersect(&self.minus_masks(&g.cv_reliable, &g), &self.study);
                        let u = geom::intersect(&g.usable_all, &self.study);
                        min_r = geom::intersect(&min_r, &r);
                        min_u = geom::intersect(&min_u, &u);
                        max_parts.push(u);
                    }
                    notes.push(
                        "approximate pose: confirmed = ∩ of pose variants, possible = ∪".into(),
                    );
                    (min_r, min_u, geom::union_all(max_parts.iter()))
                } else {
                    (reliable, usable.clone(), usable)
                };
                // Маска, которую нельзя разместить на карте, лишает подтверждённости.
                let unplaced_mask = !cfg.bad_visibility_mask.is_empty() && mapping.is_none();
                let (min_reliable, min_usable) = if unplaced_mask {
                    notes.push(
                        "static mask cannot be georeferenced: confirmed coverage withheld".into(),
                    );
                    (geom::empty(), geom::empty())
                } else {
                    (min_reliable, min_usable)
                };
                Ok(CameraEnvelope {
                    camera_id: cfg.id.clone(),
                    kind,
                    nominal: Some(nominal),
                    min_reliable,
                    min_usable,
                    max_usable,
                    mapping,
                    notes,
                    fingerprint: key,
                })
            }
        }
    }

    fn minus_masks(&self, region: &Region, g: &NominalGeometry) -> Region {
        geom::subtract(&geom::subtract(region, &g.occluded), &g.static_mask)
    }

    fn mapping_for(
        &self,
        cfg: &CameraConfig,
        pose: CameraPose,
        notes: &mut Vec<String>,
    ) -> Option<ImageToGround> {
        let cam = PinholeCamera::new(pose);
        match &cfg.ground_mapping {
            Some(m) => {
                match external_image_to_ground(m, cfg.max_range_m * 3.0, Some(cam.ground_xy())) {
                    Some(Ok(map)) => Some(map),
                    Some(Err(e)) => {
                        notes.push(format!("external homography rejected: {e}"));
                        None
                    }
                    None => {
                        notes.push(
                        "homography without georeference: image masks cannot be placed on the map"
                            .into(),
                    );
                        None
                    }
                }
            }
            None => cam.image_to_ground().ok(),
        }
    }

    /// Номинальная геометрия для конкретной позы.
    pub fn nominal_geometry(
        &self,
        cfg: &CameraConfig,
        pose: CameraPose,
        notes: &mut Vec<String>,
    ) -> Result<NominalGeometry> {
        let cam = PinholeCamera::new(pose);
        let p = &self.params;
        let (footprint, includes_occlusion) = match &cfg.prepared_coverage {
            Some(prep) => {
                let parts: Vec<Region> = prep
                    .polygons
                    .iter()
                    .map(|r| rings_region(r, &format!("prepared coverage of {}", cfg.id)))
                    .collect::<Result<_>>()?;
                notes.push("prepared coverage polygon used as field of view".into());
                (geom::union_all(parts.iter()), prep.includes_occlusion)
            }
            None => (cam.ground_footprint(p.circle_segments), false),
        };
        // Готовый полигон покрытия считается уже пригодным для CV (так его
        // передаёт обследование); параметрический — ограничивается полосами.
        let (cv_usable, cv_reliable) = if cfg.prepared_coverage.is_some() {
            (footprint.clone(), footprint.clone())
        } else {
            let usable = cam.cv_band(
                &footprint,
                p.person_height_m,
                p.min_person_px_degraded,
                p.cv_rays,
            );
            let reliable = cam.cv_band(
                &footprint,
                p.person_height_m,
                p.min_person_px_reliable,
                p.cv_rays,
            );
            let reliable = geom::intersect(&reliable, &usable);
            (usable, reliable)
        };
        let occluded = if includes_occlusion {
            geom::empty()
        } else {
            self.obstacles.occlusion(
                cam.ground_xy(),
                pose.height_m,
                p.target_height_m,
                &footprint,
            )
        };
        let static_mask = if cfg.bad_visibility_mask.is_empty() {
            geom::empty()
        } else {
            match self.mapping_for(cfg, pose, notes) {
                Some(map) => {
                    geom::intersect(&map.project_polygons(&cfg.bad_visibility_mask), &footprint)
                }
                None => geom::empty(),
            }
        };
        let usable_all = geom::subtract(&geom::subtract(&cv_usable, &occluded), &static_mask);
        Ok(NominalGeometry {
            pose,
            footprint,
            cv_usable,
            cv_reliable,
            occluded,
            static_mask,
            usable_all,
        })
    }

    /// Переносит маску из координат кадра на землю района.
    pub fn project_mask(
        &self,
        cfg: &CameraConfig,
        image_polygons: &[Vec<[f64; 2]>],
    ) -> MaskProjection {
        match self.envelope(cfg) {
            Ok(env) => match &env.mapping {
                Some(map) => {
                    let ground = map.project_polygons(image_polygons);
                    let clipped = match &env.nominal {
                        Some(n) => geom::intersect(&ground, &n.footprint),
                        None => ground,
                    };
                    MaskProjection::Ground(clipped)
                }
                None => MaskProjection::Unavailable(format!(
                    "camera {} has no georeferenced image-to-ground mapping",
                    cfg.id
                )),
            },
            Err(e) => MaskProjection::Unavailable(e.to_string()),
        }
    }

    /// Фактические области камеры с учётом статуса и динамических масок.
    pub fn camera_actual(
        &self,
        cfg: &CameraConfig,
        runtime: &CameraRuntime,
        now_s: f64,
    ) -> Result<CameraActual> {
        let env = self.envelope(cfg)?;
        let status = runtime.effective_status(now_s, self.params.stale_telemetry_s);
        let blind_parts: Vec<&Region> = runtime
            .masks
            .iter()
            .filter(|m| m.effect == MaskEffect::Blind)
            .map(|m| &m.region)
            .collect();
        let degraded_parts: Vec<&Region> = runtime
            .masks
            .iter()
            .filter(|m| m.effect == MaskEffect::Degraded)
            .map(|m| &m.region)
            .collect();
        let blind = geom::union_all(blind_parts);
        let degraded = geom::union_all(degraded_parts);
        let e = geom::empty;
        let (reliable, usable, possible) = if runtime.geometry_uncertain.is_some() {
            (e(), e(), env.max_usable.clone())
        } else if runtime.fully_blocked {
            (e(), e(), e())
        } else {
            match status {
                CameraStatus::Offline => (e(), e(), e()),
                CameraStatus::Unknown => (e(), e(), env.max_usable.clone()),
                CameraStatus::Online => (
                    geom::subtract(&geom::subtract(&env.min_reliable, &blind), &degraded),
                    geom::subtract(&env.min_usable, &blind),
                    geom::subtract(&env.max_usable, &blind),
                ),
                CameraStatus::Degraded => (
                    e(),
                    geom::subtract(&env.min_usable, &blind),
                    geom::subtract(&env.max_usable, &blind),
                ),
            }
        };
        let possible = geom::union(&possible, &usable);
        let observed = !matches!(status, CameraStatus::Offline | CameraStatus::Unknown);
        let (dynamic_blind, dynamic_degraded) = if observed {
            (
                geom::intersect(&env.min_usable, &blind),
                geom::intersect(&env.min_usable, &degraded),
            )
        } else {
            (e(), e())
        };
        let mut h = DefaultHasher::new();
        env.fingerprint.hash(&mut h);
        format!("{status:?}").hash(&mut h);
        runtime.fully_blocked.hash(&mut h);
        runtime.geometry_uncertain.hash(&mut h);
        hash_region(&blind, &mut h);
        hash_region(&degraded, &mut h);
        Ok(CameraActual {
            camera_id: cfg.id.clone(),
            status,
            reliable,
            usable,
            possible,
            dynamic_blind,
            dynamic_degraded,
            envelope: env,
            fully_blocked: runtime.fully_blocked,
            geometry_uncertain: runtime.geometry_uncertain.clone(),
            state_key: h.finish(),
        })
    }

    /// Фактические области всех камер состояния.
    pub fn actuals(&self, state: &InfrastructureState) -> Result<Vec<CameraActual>> {
        state
            .cameras
            .iter()
            .map(|cfg| {
                let rt = state
                    .runtime
                    .get(&cfg.id)
                    .cloned()
                    .unwrap_or_else(|| CameraRuntime::from_config(cfg));
                self.camera_actual(cfg, &rt, state.time_s)
            })
            .collect()
    }

    /// Индексы плиток, пересекающих прямоугольник.
    pub fn tiles_for(&self, rect: &Rect<f64>) -> Vec<usize> {
        self.tiles
            .iter()
            .enumerate()
            .filter(|(_, t)| geom::rects_overlap(&t.rect, rect, 0.0))
            .map(|(i, _)| i)
            .collect()
    }
}

fn pose_variants(cfg: &CameraConfig, c: CameraPose, target_h: f64) -> Vec<CameraPose> {
    let GeometryConfidence::Approximate {
        azimuth_sigma_deg: sa,
        tilt_sigma_deg: st,
        height_sigma_m: sh,
    } = cfg.geometry
    else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for d in [-1.0, 1.0] {
        if sa > 0.0 {
            out.push(CameraPose {
                azimuth_deg: c.azimuth_deg + d * sa,
                ..c
            });
        }
        if st > 0.0 {
            out.push(CameraPose {
                tilt_deg: (c.tilt_deg + d * st).clamp(-45.0, 90.0),
                ..c
            });
        }
        if sh > 0.0 {
            out.push(CameraPose {
                height_m: (c.height_m + d * sh).max(target_h + 0.1),
                ..c
            });
        }
    }
    out
}

fn check_unique_ids(d: &District) -> Result<()> {
    fn uniq<'a>(kind: &'static str, ids: impl Iterator<Item = &'a String>) -> Result<()> {
        let mut seen = HashSet::new();
        for id in ids {
            if id.trim().is_empty() {
                return Err(CoverageError::InconsistentDistrict(format!(
                    "empty {kind} id"
                )));
            }
            if !seen.insert(id) {
                return Err(CoverageError::DuplicateId {
                    kind,
                    id: id.clone(),
                });
            }
        }
        Ok(())
    }
    uniq("camera", d.cameras.iter().map(|c| &c.id))?;
    uniq("zone", d.zones.iter().map(|z| &z.id))?;
    uniq("obstacle", d.obstacles.iter().map(|o| &o.id))?;
    uniq("block", d.blocks.iter().map(|b| &b.id))?;
    Ok(())
}

fn check_zones(zones: &[PreparedZone], obstacles: &ObstacleIndex, eps: f64) -> Result<()> {
    for (i, a) in zones.iter().enumerate() {
        for b in &zones[i + 1..] {
            if geom::rects_overlap(&a.bbox, &b.bbox, 0.0) {
                let overlap = geom::area(&geom::intersect(&a.region, &b.region));
                if overlap > eps.max(0.05) {
                    return Err(CoverageError::InconsistentDistrict(format!(
                        "zones {} and {} overlap by {overlap:.3} m²",
                        a.id, b.id
                    )));
                }
            }
        }
        for oi in obstacles.query(&a.bbox) {
            let o = &obstacles.items()[oi];
            if o.base_m <= 0.05 {
                let overlap = geom::area(&geom::intersect(&a.region, &o.region));
                if overlap > eps.max(0.05) {
                    return Err(CoverageError::InconsistentDistrict(format!(
                        "zone {} crosses ground obstacle {} by {overlap:.3} m²",
                        a.id, o.id
                    )));
                }
            }
        }
    }
    Ok(())
}

fn check_camera_position(
    cam: &CameraConfig,
    d: &District,
    obstacles: &ObstacleIndex,
    params: &ModelParams,
) -> Result<()> {
    cam.validate(params.target_height_m)?;
    if let Some(p) = cam.position {
        let [x0, y0, x1, y1] = d.bounds;
        if !(x0..=x1).contains(&p[0]) || !(y0..=y1).contains(&p[1]) {
            return Err(CoverageError::InvalidCamera {
                camera_id: cam.id.clone(),
                reason: "position outside district bounds".into(),
            });
        }
        let h = cam.height_m.unwrap_or(params.position_only_max_height_m);
        if let Some(o) = obstacles.ground_obstacle_at(Coord { x: p[0], y: p[1] }, h) {
            return Err(CoverageError::InvalidCamera {
                camera_id: cam.id.clone(),
                reason: format!("mounted inside obstacle {}", o.id),
            });
        }
    }
    Ok(())
}

fn build_tiles(
    d: &District,
    study: &Region,
    zones: &[PreparedZone],
    gaps: &Region,
    size: f64,
) -> Vec<Tile> {
    let [x0, y0, x1, y1] = d.bounds;
    let nx = ((x1 - x0) / size).ceil().max(1.0) as usize;
    let ny = ((y1 - y0) / size).ceil().max(1.0) as usize;
    let mut tiles = Vec::with_capacity(nx * ny);
    for j in 0..ny {
        for i in 0..nx {
            let rx0 = x0 + i as f64 * size;
            let ry0 = y0 + j as f64 * size;
            let rect = Rect::new(
                Coord { x: rx0, y: ry0 },
                Coord {
                    x: (rx0 + size).min(x1),
                    y: (ry0 + size).min(y1),
                },
            );
            let rect_region = MultiPolygon::new(vec![rect.to_polygon()]);
            let tile_study = geom::intersect(study, &rect_region);
            if geom::is_empty(&tile_study) {
                continue;
            }
            let tile_zones: Vec<(usize, Region)> = zones
                .iter()
                .enumerate()
                .filter(|(_, z)| geom::rects_overlap(&z.bbox, &rect, 0.0))
                .filter_map(|(zi, z)| {
                    let part = geom::intersect(&z.region, &rect_region);
                    (!geom::is_empty(&part)).then_some((zi, part))
                })
                .collect();
            tiles.push(Tile {
                rect,
                study_area_m2: geom::area(&tile_study),
                study: tile_study,
                zones: tile_zones,
                gaps: geom::intersect(gaps, &rect_region),
            });
        }
    }
    tiles
}

/// Группировка камер по плиткам: для каждой плитки — индексы камер, чья
/// верхняя номинальная оценка покрытия пересекает плитку (фактические и
/// возможные области всегда лежат внутри неё).
pub fn cameras_by_tile(engine: &CoverageEngine, actuals: &[CameraActual]) -> Vec<Vec<usize>> {
    let mut by_tile: BTreeMap<usize, Vec<usize>> = BTreeMap::new();
    for (ci, a) in actuals.iter().enumerate() {
        let reach = geom::union(&a.envelope.max_usable, &a.possible);
        if let Some(b) = geom::bbox(&reach) {
            for ti in engine.tiles_for(&b) {
                by_tile.entry(ti).or_default().push(ci);
            }
        }
    }
    (0..engine.tiles().len())
        .map(|t| by_tile.remove(&t).unwrap_or_default())
        .collect()
}
