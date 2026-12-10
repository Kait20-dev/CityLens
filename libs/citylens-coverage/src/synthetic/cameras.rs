//! Синтетические камеры района: 47 камер с заданной структурой наблюдения
//! по кварталам. Позиции привязаны к геометрии улиц (опоры у бордюра, фасады),
//! ориентация задаётся точкой наведения: азимут и наклон вычисляются из неё.

use geo::Coord;

use super::geo_util::Rng;
use super::layout::{s_at, Layout, CENTRAL, EAST, GARDEN, MARKET, NORTH, SOUTH, WEST};
use crate::camera::{
    CameraConfig, CameraStatus, GeometryConfidence, GroundMappingConfig, MountType,
};
use crate::projection::Homography;

/// Описание камеры для генератора.
struct Spec {
    id: &'static str,
    label: &'static str,
    pos: Coord<f64>,
    height: f64,
    target: Coord<f64>,
    hfov: f64,
    res: [u32; 2],
    mount: MountType,
    group: Option<&'static str>,
}

fn range_for(res: [u32; 2]) -> f64 {
    match res[0] {
        w if w >= 3840 => 90.0,
        w if w >= 2560 => 75.0,
        w if w >= 1920 => 60.0,
        _ => 45.0,
    }
}

fn build(spec: Spec, rng: &mut Rng) -> CameraConfig {
    let dx = spec.target.x - spec.pos.x;
    let dy = spec.target.y - spec.pos.y;
    let dist = dx.hypot(dy).max(1.0);
    let azimuth = dx.atan2(dy).to_degrees().rem_euclid(360.0);
    let tilt = (spec.height / dist).atan().to_degrees();
    let aspect = spec.res[1] as f64 / spec.res[0] as f64;
    let vfov = 2.0
        * ((spec.hfov.to_radians() / 2.0).tan() * aspect)
            .atan()
            .to_degrees();
    CameraConfig {
        id: spec.id.to_string(),
        label: spec.label.to_string(),
        position: Some([round2(spec.pos.x), round2(spec.pos.y)]),
        height_m: Some(spec.height),
        azimuth_deg: Some(round2(azimuth)),
        tilt_deg: Some(round2(tilt)),
        hfov_deg: spec.hfov,
        vfov_deg: round2(vfov),
        resolution: spec.res,
        max_range_m: range_for(spec.res),
        mount: spec.mount,
        status: CameraStatus::Online,
        last_telemetry_s: Some(-round2(rng.range(1.0, 25.0))),
        geometry_version: 1,
        geometry: GeometryConfidence::Surveyed,
        ground_mapping: None,
        bad_visibility_mask: Vec::new(),
        prepared_coverage: None,
        group: spec.group.map(str::to_string),
    }
}

fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

fn off(c: Coord<f64>, dx: f64, dy: f64) -> Coord<f64> {
    Coord {
        x: c.x + dx,
        y: c.y + dy,
    }
}

/// Камеры района.
pub fn build_cameras(layout: &Layout, rng: &mut Rng) -> Vec<CameraConfig> {
    use MountType::{Facade, Mast, Pole, TrafficLight};
    let st = |i: usize| &layout.streets[i];
    let a = |k: &str| layout.anchors[k];
    let (c, n, s, w, m, e, g) = (
        st(CENTRAL),
        st(NORTH),
        st(SOUTH),
        st(WEST),
        st(MARKET),
        st(EAST),
        st(GARDEN),
    );
    let s_wc = s_at(layout, CENTRAL, WEST);
    let s_mc = s_at(layout, CENTRAL, MARKET);
    let s_ec = s_at(layout, CENTRAL, EAST);
    let m_c = s_at(layout, MARKET, CENTRAL);
    let m_s = s_at(layout, MARKET, SOUTH);
    let w_c = s_at(layout, WEST, CENTRAL);
    let e_c = s_at(layout, EAST, CENTRAL);
    let e_s = s_at(layout, EAST, SOUTH);
    let e_n = s_at(layout, EAST, NORTH);
    let n_m = s_at(layout, NORTH, MARKET);
    let n_e = s_at(layout, NORTH, EAST);
    let s_m = s_at(layout, SOUTH, MARKET);
    let hd = [1920, 1080];
    let qhd = [2560, 1440];
    let uhd = [3840, 2160];
    let sd = [1280, 720];
    // Угол квартала B4 у развязки: тротуар Проспекта восточнее проезжей части Восточной.
    let b4_corner = c.line.offset_point(s_ec + e.cw + 2.0, -(c.cw + 1.0));

    let specs = vec![
        // --- Центральный проспект, западная часть ---
        Spec {
            id: "CAM-01",
            label: "Перекрёсток Переулок/Проспект",
            pos: c.pole(s_wc + 14.0, -1.0),
            height: 7.5,
            target: a("i_wc"),
            hfov: 92.0,
            res: hd,
            mount: TrafficLight,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-02",
            label: "Проспект, север, у башен",
            pos: c.pole(s_wc - 55.0, 1.0),
            height: 6.0,
            target: c.walk(s_wc - 110.0, 1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-03",
            label: "Торговый квартал, фасад",
            pos: c.facade(s_wc + 105.0, -1.0),
            height: 5.0,
            target: c.walk(s_wc + 150.0, -1.0),
            hfov: 75.0,
            res: uhd,
            mount: Facade,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-04",
            label: "Проспект, середина квартала",
            pos: c.pole(0.5 * (s_wc + s_mc) + 6.0, 1.0),
            height: 8.0,
            target: c
                .line
                .offset_point(0.5 * (s_wc + s_mc) + 18.0, -(c.cw + 3.0)),
            hfov: 88.0,
            res: qhd,
            mount: Pole,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-05",
            label: "Торговый квартал, угол Рыночной",
            pos: c.facade(s_mc - 62.0, -1.0),
            height: 6.0,
            target: a("i_mc"),
            hfov: 80.0,
            res: uhd,
            mount: Facade,
            group: Some("PWR-CA-W"),
        },
        // --- Площадь (избыточное покрытие) ---
        Spec {
            id: "CAM-06",
            label: "Площадь, юго-восток",
            pos: off(a("i_mc"), -24.0, 22.0),
            height: 7.0,
            target: a("plaza_c"),
            hfov: 85.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-PLAZA"),
        },
        Spec {
            id: "CAM-07",
            label: "Площадь, запад",
            pos: off(a("plaza_c"), -58.0, -6.0),
            height: 7.0,
            target: off(a("plaza_c"), 10.0, 0.0),
            hfov: 90.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-PLAZA"),
        },
        Spec {
            id: "CAM-08",
            label: "Площадь, север",
            pos: off(a("plaza_c"), -6.0, 42.0),
            height: 8.0,
            target: off(a("plaza_c"), 0.0, -10.0),
            hfov: 95.0,
            res: qhd,
            mount: Facade,
            group: Some("PWR-PLAZA"),
        },
        // Второй объектив на обзорной мачте CAM-11: та же точка и направление,
        // более узкий угол. Его область полностью дублируется CAM-11.
        Spec {
            id: "CAM-09",
            label: "Площадь, обзорная мачта, детальный объектив",
            pos: off(a("plaza_c"), 30.0, 30.0),
            height: 10.0,
            target: off(a("plaza_c"), -15.0, -15.0),
            hfov: 70.0,
            res: sd,
            mount: Mast,
            group: Some("PWR-PLAZA"),
        },
        Spec {
            id: "CAM-10",
            label: "Площадь, юго-запад",
            pos: off(a("plaza_c"), -50.0, -30.0),
            height: 6.0,
            target: off(a("plaza_c"), 20.0, 10.0),
            hfov: 80.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-PLAZA"),
        },
        Spec {
            id: "CAM-11",
            label: "Площадь, обзорная",
            pos: off(a("plaza_c"), 30.0, 30.0),
            height: 10.0,
            target: off(a("plaza_c"), -15.0, -15.0),
            hfov: 100.0,
            res: qhd,
            mount: Mast,
            group: Some("PWR-PLAZA"),
        },
        Spec {
            id: "CAM-12",
            label: "Перекрёсток Рыночная/Проспект, СЗ угол",
            pos: m.pole(m_c + 22.0, 1.0),
            height: 7.0,
            target: a("i_mc"),
            hfov: 95.0,
            res: hd,
            mount: TrafficLight,
            group: Some("PWR-MARKET"),
        },
        Spec {
            id: "CAM-13",
            label: "Перекрёсток Рыночная/Проспект, СВ угол",
            pos: m.pole(m_c + 30.0, -1.0),
            height: 7.0,
            target: off(a("i_mc"), 2.0, -10.0),
            hfov: 90.0,
            res: hd,
            mount: TrafficLight,
            group: Some("PWR-MARKET"),
        },
        // --- Сквер (недостаточное покрытие) ---
        Spec {
            id: "CAM-14",
            label: "Проспект у сквера",
            pos: c.pole(s_mc + 42.0, -1.0),
            height: 6.0,
            target: c.walk(s_mc + 110.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        Spec {
            id: "CAM-15",
            label: "Вход в сквер",
            pos: off(a("park_c"), -95.0, 92.0),
            height: 6.0,
            target: a("park_c"),
            hfov: 75.0,
            res: sd,
            mount: Pole,
            group: Some("PWR-PARK"),
        },
        // --- Квартал у развязки (критичная одиночная камера) ---
        Spec {
            id: "CAM-16",
            label: "Развязка Восточная/Проспект, угловая мачта",
            pos: b4_corner,
            height: 10.0,
            target: off(b4_corner, 30.0, -30.0),
            hfov: 110.0,
            res: uhd,
            mount: Mast,
            group: Some("PWR-SE"),
        },
        // --- Квартал у бульвара (хорошее покрытие) ---
        Spec {
            id: "CAM-17",
            label: "Бульвар, начало",
            pos: g.pole(70.0, -1.0),
            height: 6.0,
            target: g.walk(130.0, -1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-GARDEN"),
        },
        Spec {
            id: "CAM-18",
            label: "Восточная, у бульварного квартала",
            pos: e.pole(e_c + 45.0, 1.0),
            height: 6.0,
            target: e.walk(e_c + 100.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        Spec {
            id: "CAM-19",
            label: "Проспект, север, восточная часть",
            pos: c.pole(s_ec - 30.0, 1.0),
            height: 7.0,
            target: c.walk(s_ec - 110.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        Spec {
            id: "CAM-43",
            label: "Проспект у бульвара, опора, на запад",
            pos: c.pole(s_mc + 155.0, 1.0),
            height: 7.0,
            target: c.walk(s_mc + 75.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        Spec {
            id: "CAM-44",
            label: "Проспект у бульвара, опора, на восток",
            pos: c.pole(s_mc + 155.0, 1.0),
            height: 7.0,
            target: c.walk(s_mc + 235.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        Spec {
            id: "CAM-45",
            label: "Восточная, середина бульварного квартала",
            pos: e.pole(e_c + 230.0, 1.0),
            height: 6.0,
            target: e.walk(e_c + 150.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
        // --- Квартал за бульваром (частичное перекрытие) ---
        Spec {
            id: "CAM-20",
            label: "Рыночная, восток, север",
            pos: m.pole(m_c + 160.0, -1.0),
            height: 6.0,
            target: m.walk(m_c + 220.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-MARKET"),
        },
        Spec {
            id: "CAM-21",
            label: "Бульвар, середина",
            pos: g.pole(250.0, 1.0),
            height: 6.0,
            target: g.walk(190.0, 1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-GARDEN"),
        },
        // --- Замкнутый двор B9 ---
        Spec {
            id: "CAM-22",
            label: "Северная, у замкнутого двора",
            pos: n.pole(n_e + 60.0, -1.0),
            height: 6.0,
            target: n.walk(n_e + 125.0, -1.0),
            hfov: 75.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-NORTH"),
        },
        Spec {
            id: "CAM-24",
            label: "Восточная, у замкнутого двора",
            pos: e.pole(e_n - 80.0, -1.0),
            height: 6.0,
            target: e.walk(e_n - 145.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-NORTH"),
        },
        // --- Башни (недостаточность сведений) ---
        Spec {
            id: "CAM-25",
            label: "Переулок у башен (поза приблизительна)",
            pos: w.pole(w_c + 70.0, 1.0),
            height: 6.0,
            target: w.walk(w_c + 130.0, 1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-WEST"),
        },
        Spec {
            id: "CAM-26",
            label: "Северная у башен (ориентация неизвестна)",
            pos: n.pole(200.0, -1.0),
            height: 6.0,
            target: n.walk(260.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-NORTH"),
        },
        Spec {
            id: "CAM-27",
            label: "Проспект, башни (телеметрия устарела)",
            pos: c.pole(s_wc - 150.0, 1.0),
            height: 6.0,
            target: c.walk(s_wc - 210.0, 1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-28",
            label: "Переулок, двор башен (нет геопривязки)",
            pos: w.facade(w_c + 190.0, 1.0),
            height: 5.0,
            target: w.walk(w_c + 240.0, 1.0),
            hfov: 75.0,
            res: hd,
            mount: Facade,
            group: Some("PWR-WEST"),
        },
        // --- Каре с аркой (частичное перекрытие) ---
        Spec {
            id: "CAM-29",
            label: "Переулок, восточная сторона",
            pos: w.pole(w_c - 70.0, -1.0),
            height: 5.0,
            target: w.line.offset_point(w_c - 140.0, w.cw + 1.2),
            hfov: 70.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-WEST"),
        },
        Spec {
            id: "CAM-30",
            label: "Проспект у каре",
            pos: c.pole(190.0, -1.0),
            height: 5.5,
            target: c.walk(105.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-CA-W"),
        },
        Spec {
            id: "CAM-31",
            label: "Арка, вид во двор",
            pos: a("b1_court_entry"),
            height: 4.0,
            target: a("b1_court_c"),
            hfov: 90.0,
            res: hd,
            mount: Facade,
            group: Some("PWR-WEST"),
        },
        Spec {
            id: "CAM-32",
            label: "Южная у каре",
            pos: s.pole(110.0, 1.0),
            height: 6.0,
            target: s.walk(175.0, 1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-SOUTH"),
        },
        // --- Торговый квартал, юг и проход ---
        Spec {
            id: "CAM-33",
            label: "Вход в проход с Южной",
            pos: a("walkway_s"),
            height: 5.0,
            target: a("walkway_q3"),
            hfov: 75.0,
            res: hd,
            mount: Facade,
            group: Some("PWR-SOUTH"),
        },
        Spec {
            id: "CAM-34",
            label: "Сквозной проход, северная часть",
            pos: a("walkway_q1"),
            height: 4.5,
            target: a("walkway_mid"),
            hfov: 70.0,
            res: uhd,
            mount: Facade,
            group: Some("PWR-SOUTH"),
        },
        Spec {
            id: "CAM-46",
            label: "Сквозной проход, южная часть",
            pos: a("walkway_q3"),
            height: 4.5,
            target: a("walkway_mid"),
            hfov: 70.0,
            res: hd,
            mount: Facade,
            group: Some("PWR-SOUTH"),
        },
        Spec {
            id: "CAM-47",
            label: "Южная у торгового квартала",
            pos: s.pole(s_m - 100.0, 1.0),
            height: 6.0,
            target: s.walk(s_m - 180.0, 1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-SOUTH"),
        },
        Spec {
            id: "CAM-35",
            label: "Перекрёсток Рыночная/Южная",
            pos: s.pole(s_m + 15.0, 1.0),
            height: 7.0,
            target: a("i_ms"),
            hfov: 92.0,
            res: uhd,
            mount: TrafficLight,
            group: Some("PWR-SOUTH"),
        },
        // --- Северная и Рыночная ---
        Spec {
            id: "CAM-36",
            label: "Перекрёсток Рыночная/Северная",
            pos: n.pole(n_m - 16.0, -1.0),
            height: 7.0,
            target: a("i_mn"),
            hfov: 92.0,
            res: hd,
            mount: TrafficLight,
            group: Some("PWR-MARKET"),
        },
        Spec {
            id: "CAM-37",
            label: "Северная у квартала за бульваром",
            pos: n.pole(n_m + 140.0, -1.0),
            height: 6.0,
            target: n.walk(n_m + 200.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-NORTH"),
        },
        Spec {
            id: "CAM-38",
            label: "Рыночная, запад, юг",
            pos: m.pole(m_s + 110.0, 1.0),
            height: 6.0,
            target: m.walk(m_s + 170.0, 1.0),
            hfov: 70.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-MARKET"),
        },
        Spec {
            id: "CAM-39",
            label: "Рыночная у сквера",
            pos: m.pole(m_c - 90.0, -1.0),
            height: 6.0,
            target: m.walk(m_c - 150.0, -1.0),
            hfov: 70.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-MARKET"),
        },
        Spec {
            id: "CAM-40",
            label: "Восточная у сквера",
            pos: e.pole(e_s + 80.0, 1.0),
            height: 6.0,
            target: e.walk(e_s + 140.0, 1.0),
            hfov: 70.0,
            res: sd,
            mount: Pole,
            group: Some("PWR-SE"),
        },
        Spec {
            id: "CAM-41",
            label: "Бульвар, переход",
            pos: g.pole(g.line.length() - 70.0, -1.0),
            height: 7.0,
            target: g.walk(g.line.length() - 125.0, -1.0),
            hfov: 75.0,
            res: uhd,
            mount: Pole,
            group: Some("PWR-GARDEN"),
        },
        Spec {
            id: "CAM-42",
            label: "Проспект у замкнутого двора",
            pos: c.pole(s_ec + 160.0, 1.0),
            height: 6.0,
            target: c.walk(s_ec + 95.0, 1.0),
            hfov: 75.0,
            res: hd,
            mount: Pole,
            group: Some("PWR-CA-E"),
        },
    ];
    let mut cams: Vec<CameraConfig> = specs.into_iter().map(|sp| build(sp, rng)).collect();

    // --- Недостаточность сведений (квартал B5 и двор B9) ---
    for cam in &mut cams {
        match cam.id.as_str() {
            "CAM-25" => {
                cam.geometry = GeometryConfidence::Approximate {
                    azimuth_sigma_deg: 15.0,
                    tilt_sigma_deg: 6.0,
                    height_sigma_m: 1.5,
                };
            }
            "CAM-26" => {
                cam.geometry = GeometryConfidence::PositionOnly;
                cam.azimuth_deg = None;
                cam.tilt_deg = None;
                cam.height_m = None;
            }
            "CAM-27" => {
                // Последняя телеметрия час назад: состояние неизвестно, не «отключена».
                cam.last_telemetry_s = Some(-3600.0);
            }
            "CAM-28" => {
                // Гомография из метрической калибровки есть, геопривязки нет:
                // статическую маску нельзя разместить на карте.
                cam.ground_mapping = Some(GroundMappingConfig {
                    image_to_plane: Homography([
                        -9.84, 2.31, 4.12, 0.55, -21.7, 30.4, 0.012, -1.03, 1.0,
                    ]),
                    plane_to_district: None,
                });
                cam.bad_visibility_mask =
                    vec![vec![[0.0, 0.0], [0.38, 0.0], [0.38, 0.42], [0.0, 0.42]]];
            }
            _ => {}
        }
    }
    // Камера во дворе B9 значится в реестре, но её место не установлено.
    cams.push(CameraConfig {
        id: "CAM-23".into(),
        label: "Двор B9 (место не установлено)".into(),
        position: None,
        height_m: None,
        azimuth_deg: None,
        tilt_deg: None,
        hfov_deg: 80.0,
        vfov_deg: 48.0,
        resolution: hd,
        max_range_m: 40.0,
        mount: Facade,
        status: CameraStatus::Online,
        last_telemetry_s: Some(-12.0),
        geometry_version: 1,
        geometry: GeometryConfidence::PositionOnly,
        ground_mapping: None,
        bad_visibility_mask: Vec::new(),
        prepared_coverage: None,
        group: Some("PWR-NORTH".into()),
    });
    cams.sort_by(|a, b| a.id.cmp(&b.id));
    cams
}

/// Камеры для бенчмарков: `n` опор вдоль улиц района, наведение вдоль
/// тротуара. Позиции внутри наземных препятствий пропускаются.
pub fn build_bench_cameras(layout: &Layout, n: usize, rng: &mut Rng) -> Vec<CameraConfig> {
    use geo::Contains;
    // Опора не ставится ни под кроной, ни в контуре здания или навеса.
    let ground: Vec<&crate::geom::Region> = layout.obstacles.iter().map(|o| &o.region).collect();
    let [x0, y0, x1, y1] = layout.bounds;
    let resolutions = [[1280, 720], [1920, 1080], [2560, 1440]];
    let mut out = Vec::with_capacity(n);
    let mut attempts = 0usize;
    while out.len() < n && attempts < n * 100 + 100 {
        attempts += 1;
        let st = &layout.streets[(rng.next_u64() % layout.streets.len() as u64) as usize];
        let len = st.line.length();
        let s = rng.range(5.0, (len - 5.0).max(6.0));
        let side = if rng.unit() < 0.5 { -1.0 } else { 1.0 };
        let pos = st.pole(s, side);
        let inside = pos.x > x0 + 1.0 && pos.x < x1 - 1.0 && pos.y > y0 + 1.0 && pos.y < y1 - 1.0;
        if !inside || ground.iter().any(|r| r.contains(&geo::Point::from(pos))) {
            continue;
        }
        let dir = if rng.unit() < 0.5 { 1.0 } else { -1.0 };
        let target = st.walk((s + dir * 60.0).clamp(0.0, len), side);
        let res = resolutions[(rng.next_u64() % 3) as usize];
        let spec = Spec {
            id: "BENCH",
            label: "Камера бенчмарка (синтетическая)",
            pos,
            height: rng.range(4.5, 9.0),
            target,
            hfov: rng.range(65.0, 100.0),
            res,
            mount: MountType::Pole,
            group: None,
        };
        let mut cfg = build(spec, rng);
        cfg.id = format!("BCH-{:04}", out.len() + 1);
        out.push(cfg);
    }
    out
}

/// Синтетические кандидаты для экспериментальной оптимизации размещения.
pub fn build_candidates(layout: &Layout, rng: &mut Rng) -> Vec<CameraConfig> {
    use MountType::{Facade, Mast, Pole};
    let st = |i: usize| &layout.streets[i];
    let a = |k: &str| layout.anchors[k];
    let (c, s, e, w, m) = (st(CENTRAL), st(SOUTH), st(EAST), st(WEST), st(MARKET));
    let s_ec = s_at(layout, CENTRAL, EAST);
    let e_s = s_at(layout, EAST, SOUTH);
    let w_c = s_at(layout, WEST, CENTRAL);
    let m_s = s_at(layout, MARKET, SOUTH);
    let hd = [1920, 1080];
    let qhd = [2560, 1440];
    let specs = vec![
        Spec {
            id: "CAND-01",
            label: "Сквер: мачта у фонтана",
            pos: off(a("park_c"), 34.0, 4.0),
            height: 9.0,
            target: off(a("park_c"), -40.0, 10.0),
            hfov: 100.0,
            res: qhd,
            mount: Mast,
            group: None,
        },
        Spec {
            id: "CAND-02",
            label: "Сквер: юго-восточная дорожка",
            pos: off(a("park_c"), 30.0, -34.0),
            height: 6.0,
            target: off(a("park_c"), 90.0, -80.0),
            hfov: 80.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-03",
            label: "Двор с аркой: угол двора",
            pos: off(a("b1_court_c"), -30.0, -20.0),
            height: 5.0,
            target: off(a("b1_court_c"), 15.0, 10.0),
            hfov: 95.0,
            res: hd,
            mount: Facade,
            group: None,
        },
        Spec {
            id: "CAND-04",
            label: "Развязка: резервная камера",
            pos: e.pole(e_s + 150.0, -1.0),
            height: 8.0,
            target: a("i_ec"),
            hfov: 90.0,
            res: qhd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-05",
            label: "Проспект у развязки, юг",
            pos: c.pole(s_ec + 90.0, -1.0),
            height: 7.0,
            target: c.walk(s_ec + 20.0, -1.0),
            hfov: 80.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-06",
            label: "Переулок у башен, север",
            pos: w.pole(w_c + 300.0, 1.0),
            height: 6.0,
            target: w.walk(w_c + 240.0, 1.0),
            hfov: 75.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-07",
            label: "Двор у башен",
            pos: off(a("park_c"), 0.0, 0.0),
            height: 6.0,
            target: off(a("park_c"), 0.0, 40.0),
            hfov: 80.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-08",
            label: "Южная у развязки",
            pos: s.pole(s_at(layout, SOUTH, EAST) + 60.0, 1.0),
            height: 6.0,
            target: s.walk(s_at(layout, SOUTH, EAST) + 120.0, 1.0),
            hfov: 75.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-09",
            label: "Рыночная у Южной, восток",
            pos: m.pole(m_s + 40.0, -1.0),
            height: 6.0,
            target: m.walk(m_s + 100.0, -1.0),
            hfov: 75.0,
            res: hd,
            mount: Pole,
            group: None,
        },
        Spec {
            id: "CAND-10",
            label: "Сквер: западная дорожка",
            pos: off(a("park_c"), -60.0, -35.0),
            height: 6.0,
            target: off(a("park_c"), -120.0, -30.0),
            hfov: 80.0,
            res: hd,
            mount: Pole,
            group: None,
        },
    ];
    let mut out: Vec<CameraConfig> = specs.into_iter().map(|sp| build(sp, rng)).collect();
    // CAND-07 — перенастройка: мачта во дворе B5 вместо точки по умолчанию.
    if let Some(yard_c) = layout
        .regions
        .get("b5_yard")
        .and_then(geo::Centroid::centroid)
        .map(|p| p.0)
    {
        if let Some(c7) = out.iter_mut().find(|c| c.id == "CAND-07") {
            let spec = Spec {
                id: "CAND-07",
                label: "Двор у башен: мачта",
                pos: off(yard_c, -20.0, -12.0),
                height: 8.0,
                target: off(yard_c, 20.0, 15.0),
                hfov: 100.0,
                res: qhd,
                mount: Mast,
                group: None,
            };
            *c7 = build(spec, rng);
        }
    }
    out
}
