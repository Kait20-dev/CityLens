//! Данные демонстрационного стенда: сценарии, хронология, документы.
//!
//! Один и тот же набор документов записывается командой `export` в файлы и
//! отдаётся командой `serve` по HTTP (`/data/<путь>`), поэтому стенд работает
//! и со статическими файлами, и с живым пересчётом.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};

use serde::Deserialize;
use serde_json::{json, Value};

use citylens_coverage::analysis::{evaluate, Analysis};
use citylens_coverage::criticality::{compare, n_minus_1, worst_pair_failures};
use citylens_coverage::engine::CoverageEngine;
use citylens_coverage::events::{Event, EventKind};
use citylens_coverage::export::{
    analysis_json, camera_geometry_geojson, infrastructure_geojson, metadata, scenario_payload,
    ExportOptions,
};
use citylens_coverage::model::ModelParams;
use citylens_coverage::optimize::{greedy_placement, Objective};
use citylens_coverage::raster::{exact_reference, raster_run};
use citylens_coverage::state::InfrastructureState;
use citylens_coverage::synthetic::scenarios::{
    demo_scenarios, demo_timeline, timeline_frame, Scenario, TIMELINE_END_S, TIMELINE_STEP_S,
};
use citylens_coverage::synthetic::{demo_candidates, demo_district, DEMO_SEED};

/// Размеры ячеек растрового сравнения, м.
pub const RASTER_CELLS: [f64; 4] = [0.5, 1.0, 2.0, 5.0];
/// Максимум изменений в одном запросе пересчёта.
const MAX_UI_CHANGES: usize = 200;

/// Изменение, заданное пользователем стенда.
#[derive(Debug, Deserialize)]
pub struct UiChange {
    pub camera_id: String,
    #[serde(flatten)]
    pub kind: EventKind,
}

/// Запрос пересчёта.
#[derive(Debug, Deserialize)]
pub struct EvaluateRequest {
    pub scenario: String,
    #[serde(default)]
    pub changes: Vec<UiChange>,
}

pub struct Demo {
    pub engine: CoverageEngine,
    pub base: InfrastructureState,
    pub scenarios: Vec<Scenario>,
    pub frames: Vec<Scenario>,
    pub opts: ExportOptions,
    analyses: Mutex<HashMap<String, Arc<Analysis>>>,
}

fn err<E: std::fmt::Display>(e: E) -> String {
    e.to_string()
}

impl Demo {
    pub fn new() -> Result<Self, String> {
        let district = demo_district(DEMO_SEED);
        let engine = CoverageEngine::new(district, ModelParams::default()).map_err(err)?;
        let base = engine.initial_state();
        let scenarios = demo_scenarios(engine.district());
        let timeline = demo_timeline(engine.district());
        let mut frames = Vec::new();
        let mut t = 0.0;
        while t <= TIMELINE_END_S + 1e-9 {
            frames.push(timeline_frame(t, &timeline));
            t += TIMELINE_STEP_S;
        }
        Ok(Self {
            engine,
            base,
            scenarios,
            frames,
            opts: ExportOptions::default(),
            analyses: Mutex::new(HashMap::new()),
        })
    }

    fn find(&self, id: &str) -> Option<&Scenario> {
        self.scenarios
            .iter()
            .chain(&self.frames)
            .find(|s| s.id == id)
    }

    /// Результат базового сценария (s1).
    pub fn baseline(&self) -> Result<Arc<Analysis>, String> {
        let s1 = self.scenarios.first().ok_or("no scenarios")?;
        self.analysis(s1)
    }

    /// Анализ сценария (кешируется; пересчёт инкрементальный от базового).
    pub fn analysis(&self, sc: &Scenario) -> Result<Arc<Analysis>, String> {
        if let Some(a) = self.analyses.lock().map_err(err)?.get(&sc.id) {
            return Ok(a.clone());
        }
        let state = sc.state(&self.engine, &self.base).map_err(err)?;
        let is_base = self.scenarios.first().is_some_and(|s| s.id == sc.id);
        let prev = if is_base {
            None
        } else {
            Some(self.baseline()?)
        };
        let a = Arc::new(evaluate(&self.engine, &state, prev.as_deref()).map_err(err)?);
        self.analyses
            .lock()
            .map_err(err)?
            .insert(sc.id.clone(), a.clone());
        Ok(a)
    }

    fn payload(&self, sc: &Scenario) -> Result<Value, String> {
        let a = self.analysis(sc)?;
        let base = self.baseline()?;
        let is_base = self.scenarios.first().is_some_and(|s| s.id == sc.id);
        Ok(scenario_payload(
            &self.engine,
            &sc.info(),
            &a,
            (!is_base).then_some(base.as_ref()),
            &self.opts,
        ))
    }

    fn summary(&self, sc: &Scenario, kind: &str) -> Result<Value, String> {
        let a = self.analysis(sc)?;
        let base = self.baseline()?;
        let c = compare(&base, &a);
        let t = &a.totals;
        Ok(json!({
            "id": sc.id, "kind": kind, "title": sc.title, "description": sc.description,
            "eval_time_s": sc.eval_time_s, "file": format!("{}/{}.json", if kind == "scenario" { "scenarios" } else { "timeline" }, sc.id),
            "k_min_pct": t.k_min_pct, "k_max_pct": t.k_max_pct, "weighted_k_min_pct": t.weighted_k_min_pct,
            "confirmed_m2": t.confirmed_m2, "blind_m2": t.blind_m2, "unknown_m2": t.unknown_m2,
            "redundant_m2": t.redundant_m2, "dynamic_blind_m2": t.dynamic_blind_m2,
            "cameras_by_status": t.cameras_by_status,
            "delta_k_min_pp": c.delta.k_min_pp, "lost_confirmed_m2": c.lost_confirmed_m2,
            "newly_blind_m2": c.newly_blind_m2, "newly_unknown_m2": c.newly_unknown_m2,
        }))
    }

    fn index(&self) -> Result<Value, String> {
        let scen: Vec<Value> = self
            .scenarios
            .iter()
            .map(|s| self.summary(s, "scenario"))
            .collect::<Result<_, _>>()?;
        let frames: Vec<Value> = self
            .frames
            .iter()
            .map(|s| self.summary(s, "timeline"))
            .collect::<Result<_, _>>()?;
        Ok(json!({
            "metadata": metadata(&self.engine),
            "study_area_m2": self.engine.study_area_m2(),
            "layers": {
                "category": citylens_coverage::export::CATEGORY_LAYERS,
                "all": citylens_coverage::analysis::LAYER_NAMES,
                "changes": citylens_coverage::criticality::CHANGE_LAYERS,
            },
            "scenarios": scen,
            "timeline": frames,
            "documents": self.document_paths(),
        }))
    }

    fn criticality(&self) -> Result<Value, String> {
        let base = self.baseline()?;
        let pairs = worst_pair_failures(&self.engine, &self.base, &base, 14).map_err(err)?;
        let mut pairs = pairs;
        pairs.sort_by(|a, b| b.lost_confirmed_m2.total_cmp(&a.lost_confirmed_m2));
        pairs.truncate(10);
        Ok(json!({
            "metadata": metadata(&self.engine),
            "n_minus_1": n_minus_1(&base),
            "worst_pairs": pairs,
            "worst_pairs_note": "Перебор пар среди 14 камер с наибольшим фактическим покрытием, области которых пересекаются; это эвристический отбор, а не полный перебор.",
            "priority_weights": self.engine.params().priority,
        }))
    }

    fn optimization(&self) -> Result<Value, String> {
        let base = self.baseline()?;
        let cands = demo_candidates(DEMO_SEED);
        let w = greedy_placement(
            &self.engine,
            &self.base,
            &base,
            &cands,
            5,
            Objective::Weighted,
        )
        .map_err(err)?;
        let a = greedy_placement(&self.engine, &self.base, &base, &cands, 5, Objective::Area)
            .map_err(err)?;
        Ok(
            json!({"metadata": metadata(&self.engine), "candidates": cands, "weighted": w, "area": a}),
        )
    }

    fn raster(&self) -> Result<Value, String> {
        let base = self.baseline()?;
        let runs: Vec<_> = RASTER_CELLS
            .iter()
            .map(|&c| raster_run(&self.engine, &base, c))
            .collect();
        Ok(
            json!({"metadata": metadata(&self.engine), "exact": exact_reference(&base), "raster": runs}),
        )
    }

    /// Все пути документов относительно каталога данных.
    pub fn document_paths(&self) -> Vec<String> {
        let mut p: Vec<String> = [
            "index.json",
            "district.json",
            "cameras.json",
            "infrastructure.geojson",
            "camera_geometry.geojson",
            "criticality.json",
            "optimization.json",
            "raster.json",
        ]
        .iter()
        .map(|s| s.to_string())
        .collect();
        p.extend(
            self.scenarios
                .iter()
                .map(|s| format!("scenarios/{}.json", s.id)),
        );
        p.extend(
            self.frames
                .iter()
                .map(|s| format!("timeline/{}.json", s.id)),
        );
        p
    }

    /// Документ по пути; `Ok(None)` — пути нет.
    pub fn document(&self, path: &str) -> Result<Option<Value>, String> {
        let v = match path {
            "index.json" => self.index()?,
            "district.json" => serde_json::to_value(self.engine.district()).map_err(err)?,
            "cameras.json" => {
                json!({"metadata": metadata(&self.engine), "cameras": self.engine.district().cameras})
            }
            "infrastructure.geojson" => infrastructure_geojson(&self.engine, &self.opts),
            "camera_geometry.geojson" => camera_geometry_geojson(&self.engine, &self.opts),
            "criticality.json" => self.criticality()?,
            "optimization.json" => self.optimization()?,
            "raster.json" => self.raster()?,
            _ => {
                let id = path
                    .strip_prefix("scenarios/")
                    .or_else(|| path.strip_prefix("timeline/"))
                    .and_then(|r| r.strip_suffix(".json"));
                match id.and_then(|id| self.find(id)) {
                    Some(sc) => self.payload(sc)?,
                    None => return Ok(None),
                }
            }
        };
        Ok(Some(v))
    }

    /// Пересчёт с изменениями пользователя поверх сценария или кадра.
    pub fn evaluate_request(&self, req: EvaluateRequest) -> Result<Value, String> {
        if req.changes.len() > MAX_UI_CHANGES {
            return Err(format!("too many changes (max {MAX_UI_CHANGES})"));
        }
        let sc = self
            .find(&req.scenario)
            .ok_or_else(|| format!("unknown scenario: {}", req.scenario))?;
        let before = self.analysis(sc)?;
        let mut events = sc.events.clone();
        let mut labels = Vec::new();
        for (k, ch) in req.changes.into_iter().enumerate() {
            labels.push(format!("{}: {}", ch.camera_id, kind_label(&ch.kind)));
            events.push(Event {
                id: format!("ui-{k}"),
                time_s: sc.eval_time_s,
                camera_id: ch.camera_id,
                kind: ch.kind,
                note: "изменение на стенде".into(),
            });
        }
        let custom = Scenario {
            id: format!("{}+ui", sc.id),
            title: format!("{} + изменения на стенде", sc.title),
            description: if labels.is_empty() {
                "без изменений".into()
            } else {
                labels.join("; ")
            },
            eval_time_s: sc.eval_time_s,
            events,
        };
        let state = custom.state(&self.engine, &self.base).map_err(err)?;
        let after = evaluate(&self.engine, &state, Some(&before)).map_err(err)?;
        let mut v = scenario_payload(
            &self.engine,
            &custom.info(),
            &after,
            Some(&before),
            &self.opts,
        );
        v["comparison_base"] = json!(sc.id);
        v["analysis_base"] = analysis_json(&before)["totals"].clone();
        Ok(v)
    }
}

fn kind_label(k: &EventKind) -> &'static str {
    match k {
        EventKind::CameraOffline => "отключение",
        EventKind::CameraRestored => "восстановление",
        EventKind::Glare { .. } => "засветка",
        EventKind::PartialOcclusion { .. } => "частичное перекрытие",
        EventKind::FullOcclusion => "полное перекрытие",
        EventKind::VisibilityCleared => "видимость восстановлена",
        EventKind::Degraded => "ухудшение видимости",
        EventKind::ViewChange { .. } => "смена ракурса",
        EventKind::Heartbeat { .. } => "сигнал",
        EventKind::TelemetryLost => "потеря телеметрии",
        EventKind::ConfigChange { .. } => "изменение конфигурации",
    }
}
