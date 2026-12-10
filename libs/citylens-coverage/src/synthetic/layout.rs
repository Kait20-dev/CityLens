//! Планировка синтетического района: улицы, кварталы, здания, пешеходные зоны.
//!
//! Район полностью вымышлен. Улицы — сглаженные ломаные разной ширины;
//! проезжие части и тротуары строятся буферами осевых линий, поэтому тротуары
//! по построению примыкают к проезжей части и не заходят в кварталы. Кварталы —
//! дополнение коридоров улиц в границах района. Здания размещаются вдоль
//! фронта квартала с отступом, дворы и арки вырезаются булевыми операциями.

use geo::{Area, Centroid, Coord, MultiPolygon, Orient};

use super::geo_util::{disc, inset, oriented_rect, outset, poly_around, Polyline, Rng};
use crate::geom::{self, Region};
use crate::model::{Intensity, ZoneKind};
use crate::obstacles::ObstacleKind;

/// Улица.
#[derive(Debug, Clone)]
pub struct Street {
    pub id: &'static str,
    pub name: &'static str,
    pub line: Polyline,
    /// Половина ширины проезжей части, м.
    pub cw: f64,
    /// Ширина тротуара, м.
    pub sw: f64,
    pub intensity: Intensity,
}

impl Street {
    /// Точка опоры у бордюра (`side = +1` — слева по направлению улицы).
    pub fn pole(&self, s: f64, side: f64) -> Coord<f64> {
        self.line.offset_point(s, side * (self.cw + 0.8))
    }
    /// Точка на фасаде (полоса отступа между тротуаром и зданием).
    pub fn facade(&self, s: f64, side: f64) -> Coord<f64> {
        self.line.offset_point(s, side * (self.cw + self.sw + 0.25))
    }
    /// Точка на середине тротуара.
    pub fn walk(&self, s: f64, side: f64) -> Coord<f64> {
        self.line.offset_point(s, side * (self.cw + self.sw / 2.0))
    }
}

/// Объект-препятствие до сериализации.
#[derive(Debug, Clone)]
pub struct ObstacleDraft {
    pub id: String,
    pub kind: ObstacleKind,
    pub region: Region,
    pub base_m: f64,
    pub top_m: f64,
    pub block_id: Option<String>,
    pub usage: Option<String>,
}

/// Зона до сериализации.
#[derive(Debug, Clone)]
pub struct ZoneDraft {
    pub id: String,
    pub name: String,
    pub kind: ZoneKind,
    pub region: Region,
    pub block_id: Option<String>,
    pub intensity: Intensity,
}

/// Квартал.
#[derive(Debug, Clone)]
pub struct BlockDraft {
    pub id: &'static str,
    pub name: &'static str,
    pub profile: &'static str,
    pub region: Region,
}

/// Готовая планировка.
#[derive(Debug, Clone)]
pub struct Layout {
    pub bounds: [f64; 4],
    pub streets: Vec<Street>,
    /// Пересечения: (улица A, улица B, точка).
    pub intersections: Vec<(usize, usize, Coord<f64>)>,
    pub carriageways: Vec<Region>,
    pub sidewalks: Region,
    pub blocks: Vec<BlockDraft>,
    pub obstacles: Vec<ObstacleDraft>,
    pub zones: Vec<ZoneDraft>,
    pub lawns: Vec<Region>,
    pub water: Vec<Region>,
    pub medians: Vec<Region>,
    pub landmarks: Vec<(String, String, String, Coord<f64>)>,
    /// Именованные точки для расстановки камер.
    pub anchors: std::collections::BTreeMap<&'static str, Coord<f64>>,
    pub regions: std::collections::BTreeMap<&'static str, Region>,
}

pub const BOUNDS: [f64; 4] = [0.0, 110.0, 1400.0, 890.0];
pub const CENTRAL: usize = 0;
pub const NORTH: usize = 1;
pub const SOUTH: usize = 2;
pub const WEST: usize = 3;
pub const MARKET: usize = 4;
pub const EAST: usize = 5;
pub const GARDEN: usize = 6;

fn base_streets() -> Vec<Street> {
    let mk = |id, name, pts: &[[f64; 2]], cw, sw, intensity| Street {
        id,
        name,
        line: Polyline::new(pts).smoothed(3),
        cw,
        sw,
        intensity,
    };
    vec![
        mk(
            "central",
            "Центральный проспект",
            &[
                [-40.0, 470.0],
                [250.0, 488.0],
                [520.0, 522.0],
                [760.0, 512.0],
                [1000.0, 488.0],
                [1200.0, 468.0],
                [1440.0, 480.0],
            ],
            11.0,
            7.0,
            Intensity::High,
        ),
        mk(
            "north",
            "Северная улица",
            &[
                [-40.0, 832.0],
                [400.0, 852.0],
                [800.0, 838.0],
                [1100.0, 868.0],
                [1440.0, 858.0],
            ],
            6.0,
            3.5,
            Intensity::Medium,
        ),
        mk(
            "south",
            "Южная улица",
            &[
                [-40.0, 152.0],
                [350.0, 172.0],
                [700.0, 142.0],
                [1050.0, 162.0],
                [1440.0, 130.0],
            ],
            6.0,
            3.0,
            Intensity::Medium,
        ),
        mk(
            "west",
            "Западный переулок",
            &[
                [300.0, 60.0],
                [318.0, 300.0],
                [332.0, 500.0],
                [352.0, 940.0],
            ],
            4.5,
            2.2,
            Intensity::Low,
        ),
        mk(
            "market",
            "Рыночная улица",
            &[
                [722.0, 60.0],
                [703.0, 300.0],
                [728.0, 520.0],
                [758.0, 940.0],
            ],
            7.0,
            4.5,
            Intensity::High,
        ),
        mk(
            "east",
            "Восточная улица",
            &[
                [1122.0, 60.0],
                [1098.0, 300.0],
                [1090.0, 470.0],
                [1122.0, 940.0],
            ],
            5.5,
            3.0,
            Intensity::Medium,
        ),
    ]
}

/// Строит планировку района. Детерминирована при фиксированном `seed`.
pub fn build_layout(seed: u64) -> Layout {
    let mut rng = Rng::new(seed);
    let mut streets = base_streets();
    let i_mc = streets[MARKET]
        .line
        .intersection(&streets[CENTRAL].line)
        .unwrap_or(Coord { x: 728.0, y: 516.0 });
    let i_en = streets[EAST]
        .line
        .intersection(&streets[NORTH].line)
        .unwrap_or(Coord {
            x: 1112.0,
            y: 866.0,
        });
    // Бульвар идёт диагонально между двумя перекрёстками с изгибом.
    streets.push(Street {
        id: "garden",
        name: "Садовый бульвар",
        line: Polyline::from_coords(vec![
            i_mc,
            Coord { x: 860.0, y: 600.0 },
            Coord { x: 935.0, y: 720.0 },
            i_en,
        ])
        .smoothed(3),
        cw: 4.0,
        sw: 2.5,
        intensity: Intensity::Medium,
    });

    let [x0, y0, x1, y1] = BOUNDS;
    let bounds_region = geom::rect_region(x0, y0, x1, y1);
    let carriageways: Vec<Region> = streets
        .iter()
        .map(|s| geom::intersect(&s.line.band(s.cw), &bounds_region))
        .collect();
    let carriage_all = geom::union_all(carriageways.iter());
    let corridors: Vec<Region> = streets.iter().map(|s| s.line.band(s.cw + s.sw)).collect();
    let corridor_all = geom::intersect(&geom::union_all(corridors.iter()), &bounds_region);
    let sidewalks = geom::subtract(&corridor_all, &carriage_all);

    let mut intersections = Vec::new();
    for a in 0..streets.len() {
        for b in a + 1..streets.len() {
            if let Some(p) = streets[a].line.intersection(&streets[b].line) {
                if p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1 {
                    intersections.push((a, b, p));
                }
            }
        }
    }

    let blocks = classify_blocks(&streets, &geom::subtract(&bounds_region, &corridor_all));
    let mut anchors = std::collections::BTreeMap::new();
    anchors.insert("i_mc", i_mc);
    anchors.insert("i_en", i_en);
    let mut layout = Layout {
        bounds: BOUNDS,
        streets,
        intersections,
        carriageways,
        sidewalks,
        blocks,
        obstacles: Vec::new(),
        zones: Vec::new(),
        lawns: Vec::new(),
        water: Vec::new(),
        medians: Vec::new(),
        landmarks: Vec::new(),
        anchors,
        regions: std::collections::BTreeMap::new(),
    };
    populate(&mut layout, &mut rng);
    layout
}

/// Точка входа во двор под аркой: первая точка двора к югу от арки на
/// вертикали `x`, смещённая на 2.5 м внутрь двора.
fn court_entry(court: &Region, x: f64) -> Option<Coord<f64>> {
    use geo::Contains;
    let bb = geom::bbox(court)?;
    let mut y = bb.max().y;
    while y > bb.min().y {
        if court.contains(&geo::Point::new(x, y)) {
            return Some(Coord { x, y: y - 2.5 });
        }
        y -= 0.5;
    }
    None
}

fn classify_blocks(streets: &[Street], remainder: &Region) -> Vec<BlockDraft> {
    let side_of = |line: &Polyline, p: Coord<f64>| {
        let s = line.project(p);
        let q = line.point_at(s);
        let t = line.tangent_at(s);
        t.x * (p.y - q.y) - t.y * (p.x - q.x)
    };
    let mut out: Vec<BlockDraft> = Vec::new();
    for poly in &remainder.0 {
        if poly.unsigned_area() < 5000.0 {
            continue;
        }
        let Some(c) = poly.centroid() else { continue };
        let c = c.0;
        // Полосы за Северной и Южной улицами — край района, не кварталы.
        if side_of(&streets[NORTH].line, c) > 0.0 || side_of(&streets[SOUTH].line, c) < 0.0 {
            continue;
        }
        let north = side_of(&streets[CENTRAL].line, c) > 0.0;
        // Для улиц, идущих на север, «слева» = запад.
        let col = if side_of(&streets[WEST].line, c) > 0.0 {
            0
        } else if side_of(&streets[MARKET].line, c) > 0.0 {
            1
        } else if side_of(&streets[EAST].line, c) > 0.0 {
            2
        } else {
            3
        };
        let (id, name, profile) = match (north, col) {
            (false, 0) => ("B1", "Жилой квартал с аркой", "partial_occlusion"),
            (false, 1) => ("B2", "Торговый квартал", "good"),
            (false, 2) => ("B3", "Сквер", "insufficient"),
            (false, _) => ("B4", "Квартал у развязки", "critical_single_camera"),
            (true, 0) => ("B5", "Башни у переулка", "insufficient_data"),
            (true, 1) => ("B6", "Площадь и галерея", "redundant"),
            (true, 2) => {
                if side_of(&streets[GARDEN].line, c) > 0.0 {
                    ("B8", "Квартал за бульваром", "partial_occlusion")
                } else {
                    ("B7", "Квартал у бульвара", "good")
                }
            }
            (true, _) => ("B9", "Замкнутый двор", "insufficient_data"),
        };
        let region = MultiPolygon::new(vec![poly.clone().orient(geo::orient::Direction::Default)]);
        out.push(BlockDraft {
            id,
            name,
            profile,
            region,
        });
    }
    out.sort_by_key(|b| b.id);
    out
}

/// Учёт занятой территории: зоны не пересекаются по построению.
struct Claims {
    claimed: Region,
    ground: Region,
}

impl Claims {
    fn take(&mut self, region: &Region) -> Region {
        let free = geom::subtract(&geom::subtract(region, &self.claimed), &self.ground);
        let free = geom::clean(&free, 0.5);
        self.claimed = geom::union(&self.claimed, &free);
        free
    }
}

fn block_region(layout: &Layout, id: &str) -> Region {
    layout
        .blocks
        .iter()
        .find(|b| b.id == id)
        .map(|b| b.region.clone())
        .unwrap_or_else(geom::empty)
}

// Внутренний помощник генератора: все аргументы — поля одного препятствия,
// отдельная структура только удлинила бы 18 мест вызова.
#[allow(clippy::too_many_arguments)]
fn add_obstacle(
    layout: &mut Layout,
    id: String,
    kind: ObstacleKind,
    region: &Region,
    base_m: f64,
    top_m: f64,
    block: Option<&str>,
    usage: Option<&str>,
) {
    for (k, poly) in region.0.iter().enumerate() {
        if poly.unsigned_area() < 0.5 {
            continue;
        }
        let pid = if region.0.len() > 1 {
            format!("{id}-{}", k + 1)
        } else {
            id.clone()
        };
        layout.obstacles.push(ObstacleDraft {
            id: pid,
            kind,
            region: MultiPolygon::new(vec![poly.clone()]),
            base_m,
            top_m,
            block_id: block.map(str::to_string),
            usage: usage.map(str::to_string),
        });
    }
}

/// Здания вдоль фронта квартала.
fn frontage_buildings(
    block: &Region,
    reserved: &Region,
    rng: &mut Rng,
    depth: (f64, f64),
    length: (f64, f64),
) -> Vec<Region> {
    let inner = inset(block, 0.5);
    let Some(outer_poly) = inner
        .0
        .iter()
        .max_by(|a, b| a.unsigned_area().total_cmp(&b.unsigned_area()))
    else {
        return Vec::new();
    };
    let ring = outer_poly.clone().orient(geo::orient::Direction::Default);
    let path = Polyline::from_coords(ring.exterior().0.clone());
    let total = path.length();
    let mut s = rng.range(0.0, 12.0);
    let mut placed: Vec<Region> = Vec::new();
    while s < total - 10.0 {
        let len = rng.range(length.0, length.1);
        let d = rng.range(depth.0, depth.1);
        let e = (s + len).min(total);
        let a = path.point_at(s);
        let b = path.point_at(e);
        let a2 = path.offset_point(s, d);
        let b2 = path.offset_point(e, d);
        let mut shape = poly_around(
            Coord { x: 0.0, y: 0.0 },
            &[[a.x, a.y], [b.x, b.y], [b2.x, b2.y], [a2.x, a2.y]],
        );
        if rng.unit() < 0.3 {
            // Г-образное крыло в глубину квартала.
            let t = path.tangent_at(e);
            let wing_c = path.offset_point(e - 6.0, d + 6.0);
            shape = geom::union(
                &shape,
                &oriented_rect(wing_c, Coord { x: -t.y, y: t.x }, 14.0, 12.0),
            );
        }
        let taken = geom::union_all(placed.iter());
        let candidate = geom::subtract(
            &geom::subtract(&geom::intersect(&shape, &inner), &outset(&taken, 4.0)),
            reserved,
        );
        for poly in &candidate.0 {
            if poly.unsigned_area() > 150.0 {
                placed.push(MultiPolygon::new(vec![poly.clone()]));
            }
        }
        s = e + rng.range(5.0, 14.0);
    }
    placed
}

fn populate(layout: &mut Layout, rng: &mut Rng) {
    let i_mc = layout.anchors["i_mc"];
    let streets = layout.streets.clone();
    let central = &streets[CENTRAL];
    let s_wc = central
        .line
        .project(intersection_point(layout, CENTRAL, WEST));
    let s_mc = central.line.project(i_mc);
    let s_ec = central
        .line
        .project(intersection_point(layout, CENTRAL, EAST));
    layout
        .anchors
        .insert("i_wc", intersection_point(layout, CENTRAL, WEST));
    layout
        .anchors
        .insert("i_ec", intersection_point(layout, CENTRAL, EAST));
    layout
        .anchors
        .insert("i_ms", intersection_point(layout, SOUTH, MARKET));
    layout
        .anchors
        .insert("i_mn", intersection_point(layout, NORTH, MARKET));
    layout
        .anchors
        .insert("i_ws", intersection_point(layout, SOUTH, WEST));
    layout
        .anchors
        .insert("i_es", intersection_point(layout, SOUTH, EAST));
    layout
        .anchors
        .insert("i_wn", intersection_point(layout, NORTH, WEST));

    // --- Площадь (B6) ---
    let b6 = block_region(layout, "B6");
    let plaza = geom::intersect(
        &b6,
        &poly_around(
            i_mc,
            &[
                [-130.0, 8.0],
                [-10.0, 8.0],
                [-10.0, 92.0],
                [-52.0, 112.0],
                [-130.0, 74.0],
            ],
        ),
    );
    layout.regions.insert("plaza", plaza.clone());
    let plaza_c = plaza.centroid().map(|p| p.0).unwrap_or(i_mc);
    layout.anchors.insert("plaza_c", plaza_c);

    // --- Сквер (B3) ---
    let b3 = block_region(layout, "B3");
    let park_core = inset(&b3, 45.0);
    let park_c = park_core
        .centroid()
        .map(|p| p.0)
        .or_else(|| b3.centroid().map(|p| p.0))
        .unwrap_or(Coord { x: 900.0, y: 320.0 });
    layout.anchors.insert("park_c", park_c);
    let bb = geom::bbox(&b3).expect("park bbox");
    let park_inner = inset(&b3, 0.4);
    let paths = [
        Polyline::new(&[
            [bb.min().x + 5.0, bb.max().y - 8.0],
            [park_c.x - 60.0, park_c.y + 40.0],
            [park_c.x - 22.0, park_c.y + 18.0],
        ])
        .smoothed(2),
        Polyline::new(&[
            [park_c.x + 22.0, park_c.y - 16.0],
            [park_c.x + 80.0, park_c.y - 70.0],
            [bb.max().x - 5.0, bb.min().y + 8.0],
        ])
        .smoothed(2),
        Polyline::new(&[
            [park_c.x + 4.0, bb.max().y + 2.0],
            [park_c.x + 10.0, park_c.y + 60.0],
            [park_c.x, park_c.y + 28.0],
        ])
        .smoothed(2),
        Polyline::new(&[
            [bb.max().x + 2.0, park_c.y + 12.0],
            [park_c.x + 70.0, park_c.y + 20.0],
            [park_c.x + 28.0, park_c.y + 6.0],
        ])
        .smoothed(2),
        Polyline::new(&[
            [bb.min().x - 2.0, park_c.y - 30.0],
            [park_c.x - 70.0, park_c.y - 40.0],
            [park_c.x - 24.0, park_c.y - 12.0],
        ])
        .smoothed(2),
    ];
    let path_union = geom::union_all(paths.iter().map(|p| p.band(2.0)).collect::<Vec<_>>().iter());
    let ring = geom::subtract(&disc(park_c, 30.0, 96), &disc(park_c, 26.0, 96));
    let park_paths = geom::subtract(
        &geom::intersect(&geom::union(&path_union, &ring), &park_inner),
        &disc(park_c, 26.0, 96),
    );
    let fountain_plaza = geom::intersect(&disc(park_c, 26.0, 96), &park_inner);
    layout.lawns.push(b3.clone());
    layout.water.push(disc(park_c, 9.0, 64));
    add_obstacle(
        layout,
        "OB-FOUNTAIN".into(),
        ObstacleKind::Other,
        &disc(park_c, 9.0, 64),
        0.0,
        1.0,
        Some("B3"),
        None,
    );
    let pavilion = geom::intersect(
        &oriented_rect(
            Coord {
                x: park_c.x - 75.0,
                y: park_c.y - 5.0,
            },
            Coord { x: 0.94, y: 0.34 },
            12.0,
            9.0,
        ),
        &park_inner,
    );
    add_obstacle(
        layout,
        "OB-PAVILION".into(),
        ObstacleKind::Building,
        &pavilion,
        0.0,
        4.5,
        Some("B3"),
        Some("public"),
    );
    let tree_area = inset(&b3, 6.0);
    let mut trees = 0;
    let mut attempts = 0;
    while trees < 34 && attempts < 600 {
        attempts += 1;
        let tb = geom::bbox(&tree_area).expect("tree bbox");
        let p = Coord {
            x: rng.range(tb.min().x, tb.max().x),
            y: rng.range(tb.min().y, tb.max().y),
        };
        use geo::Contains;
        if !tree_area.contains(&geo::Point::from(p))
            || (p.x - park_c.x).hypot(p.y - park_c.y) < 36.0
        {
            continue;
        }
        let r = rng.range(3.0, 5.0);
        trees += 1;
        add_obstacle(
            layout,
            format!("TR-P{trees:02}"),
            ObstacleKind::TreeCanopy,
            &disc(p, r, 16),
            rng.range(2.6, 3.2),
            rng.range(8.0, 12.0),
            Some("B3"),
            None,
        );
    }

    // --- Проход через торговый квартал (B2) ---
    let b2 = block_region(layout, "B2");
    let s_mid = 0.5 * (s_wc + s_mc);
    let wa = central
        .line
        .offset_point(s_mid, -(central.cw + central.sw) + 1.0);
    let south = &streets[SOUTH];
    let s_south = south.line.project(wa);
    let wb = south.line.offset_point(s_south, south.cw + south.sw - 1.0);
    let walkway_line = Polyline::from_coords(vec![
        wa,
        Coord {
            x: 0.5 * (wa.x + wb.x) + 18.0,
            y: 0.5 * (wa.y + wb.y),
        },
        wb,
    ])
    .smoothed(2);
    let walkway = geom::intersect(&walkway_line.band(3.0), &b2);
    layout.regions.insert("walkway", walkway.clone());
    layout.anchors.insert(
        "walkway_mid",
        walkway_line.point_at(walkway_line.length() / 2.0),
    );
    layout.anchors.insert("walkway_n", wa);
    layout.anchors.insert("walkway_s", wb);
    layout.anchors.insert(
        "walkway_q1",
        walkway_line.point_at(walkway_line.length() * 0.25),
    );
    layout.anchors.insert(
        "walkway_q3",
        walkway_line.point_at(walkway_line.length() * 0.75),
    );

    // --- Здания ---
    let mut building_count = 0;
    let mut next_id = |prefix: &str| {
        building_count += 1;
        format!("{prefix}-{building_count:03}")
    };
    for bid in ["B2", "B4", "B5", "B6", "B7", "B8"] {
        let block = block_region(layout, bid);
        let reserved = match bid {
            "B6" => outset(&plaza, 2.0),
            "B2" => outset(&walkway, 1.0),
            _ => geom::empty(),
        };
        let (depth, length, heights, usage) = match bid {
            "B2" | "B6" | "B7" => ((12.0, 18.0), (24.0, 52.0), (9.0, 24.0), "commercial"),
            "B5" | "B8" => ((10.0, 13.0), (20.0, 40.0), (6.0, 9.0), "commercial"),
            _ => ((11.0, 16.0), (22.0, 46.0), (15.0, 27.0), "residential"),
        };
        for b in frontage_buildings(&block, &reserved, rng, depth, length) {
            let h = rng.range(heights.0, heights.1);
            let id = next_id("BLD");
            add_obstacle(
                layout,
                id,
                ObstacleKind::Building,
                &b,
                0.0,
                h,
                Some(bid),
                Some(usage),
            );
        }
    }
    // Башни во внутренних частях кварталов B5 и B8.
    for (bid, count) in [("B5", 3), ("B8", 2)] {
        let block = block_region(layout, bid);
        let core = inset(&block, 34.0);
        let Some(cc) = core.centroid().map(|p| p.0) else {
            continue;
        };
        let offsets = [[-38.0, 22.0], [36.0, -20.0], [-5.0, -45.0]];
        let mut towers = Vec::new();
        for o in offsets.iter().take(count) {
            let c = Coord {
                x: cc.x + o[0],
                y: cc.y + o[1],
            };
            let ang: f64 = rng.range(0.0, 1.2);
            let t = oriented_rect(
                c,
                Coord {
                    x: ang.cos(),
                    y: ang.sin(),
                },
                24.0,
                20.0,
            );
            let t = geom::intersect(&t, &core);
            if geom::area(&t) > 200.0 {
                let id = next_id("TWR");
                add_obstacle(
                    layout,
                    id,
                    ObstacleKind::Building,
                    &t,
                    0.0,
                    rng.range(48.0, 75.0),
                    Some(bid),
                    Some("residential"),
                );
                towers.push(t);
            }
        }
        if bid == "B5" {
            // Двор между башнями — частная территория, реестр камер неполон.
            let yard = geom::subtract(
                &geom::intersect(&disc(cc, 62.0, 64), &core),
                &outset(&geom::union_all(towers.iter()), 0.01),
            );
            layout.regions.insert("b5_yard", yard);
        }
    }
    // Каре с аркой (B1) и замкнутый двор (B9).
    for (bid, arch) in [("B1", true), ("B9", false)] {
        let block = block_region(layout, bid);
        let outer = inset(&block, 0.5);
        let court = inset(&block, 19.0);
        let ring_building = geom::subtract(&outer, &court);
        let h = if arch { 21.0 } else { 24.0 };
        if arch {
            let bb = geom::bbox(&court).expect("court bbox");
            let px = bb.min().x + 0.45 * (bb.max().x - bb.min().x);
            let top = central.line.point_at(central.line.project(Coord {
                x: px,
                y: bb.max().y,
            }));
            let passage = oriented_rect(
                Coord {
                    x: px,
                    y: 0.5 * (top.y + bb.max().y),
                },
                Coord { x: 0.0, y: 1.0 },
                (top.y - bb.max().y).abs() + 8.0,
                4.5,
            );
            let arch_part = geom::intersect(&ring_building, &passage);
            let ground_part = geom::subtract(&ring_building, &passage);
            add_obstacle(
                layout,
                format!("BLD-{bid}-RING"),
                ObstacleKind::Building,
                &ground_part,
                0.0,
                h,
                Some(bid),
                Some("residential"),
            );
            add_obstacle(
                layout,
                format!("ARCH-{bid}"),
                ObstacleKind::Arch,
                &arch_part,
                4.5,
                h,
                Some(bid),
                Some("residential"),
            );
            let passage_zone = geom::subtract(&geom::intersect(&passage, &block), &court);
            layout.regions.insert("b1_passage", passage_zone);
            layout.anchors.insert(
                "b1_arch",
                Coord {
                    x: px,
                    y: bb.max().y,
                },
            );
        } else {
            add_obstacle(
                layout,
                format!("BLD-{bid}-RING"),
                ObstacleKind::Building,
                &ring_building,
                0.0,
                h,
                Some(bid),
                Some("residential"),
            );
        }
        // Благоустроенная часть двора (детская площадка, проходы) — пешеходная
        // зона; остальная внутренняя территория (газоны, парковка) в S не входит.
        // У каре с аркой площадка примыкает к арке, у замкнутого двора — в центре.
        let entry = if arch {
            court_entry(&court, layout.anchors["b1_arch"].x)
        } else {
            None
        };
        let court_c = match entry {
            Some(e) => Some(Coord {
                x: e.x,
                y: e.y - 42.0,
            }),
            None => court.centroid().map(|p| p.0),
        };
        let court_zone = match court_c {
            Some(cc) => geom::intersect(&court, &disc(cc, 40.0, 64)),
            None => court.clone(),
        };
        if let Some(e) = entry {
            layout.anchors.insert("b1_court_entry", e);
            let lane = geom::intersect(
                &geom::rect_region(e.x - 3.0, e.y - 20.0, e.x + 3.0, e.y + 3.0),
                &court,
            );
            layout
                .regions
                .insert("b1_court", geom::union(&court_zone, &lane));
        } else {
            layout.regions.insert(
                if arch { "b1_court" } else { "b9_court" },
                court_zone.clone(),
            );
        }
        if let Some(cc) = court_c {
            layout
                .anchors
                .insert(if arch { "b1_court_c" } else { "b9_court_c" }, cc);
            let shed = oriented_rect(
                Coord {
                    x: cc.x + 14.0,
                    y: cc.y - 10.0,
                },
                Coord { x: 1.0, y: 0.2 },
                7.0,
                4.5,
            );
            add_obstacle(
                layout,
                format!("SHED-{bid}"),
                ObstacleKind::Other,
                &geom::intersect(&shed, &court),
                0.0,
                2.8,
                Some(bid),
                None,
            );
            for k in 0..5 {
                let p = Coord {
                    x: cc.x + rng.range(-30.0, 30.0),
                    y: cc.y + rng.range(-25.0, 25.0),
                };
                add_obstacle(
                    layout,
                    format!("TR-{bid}{k}"),
                    ObstacleKind::TreeCanopy,
                    &geom::intersect(&disc(p, rng.range(3.0, 4.5), 16), &court),
                    2.8,
                    10.0,
                    Some(bid),
                    None,
                );
            }
            layout
                .lawns
                .push(geom::intersect(&disc(cc, 12.0, 32), &court));
        }
    }
    // Стройплощадка с забором (B4).
    let b4 = block_region(layout, "B4");
    let site = inset(&b4, 30.0);
    if let Some(sc) = site.centroid().map(|p| p.0) {
        let outer = geom::intersect(
            &geom::rect_region(sc.x - 32.0, sc.y - 22.0, sc.x + 32.0, sc.y + 22.0),
            &site,
        );
        let fence = geom::subtract(&outer, &inset(&outer, 0.4));
        add_obstacle(
            layout,
            "FENCE-B4".into(),
            ObstacleKind::Fence,
            &fence,
            0.0,
            2.5,
            Some("B4"),
            None,
        );
    }

    // --- Уличные объекты: остановки, киоски, рекламные щиты, деревья ---
    let stops = [
        ("ST-1", "Остановка «Переулок»", CENTRAL, s_wc + 55.0, -1.0),
        ("ST-2", "Остановка «Рынок»", CENTRAL, s_mc - 60.0, 1.0),
        ("ST-3", "Остановка «Сквер»", CENTRAL, s_mc + 95.0, -1.0),
        ("ST-4", "Остановка «Восточная»", CENTRAL, s_ec + 60.0, 1.0),
        (
            "ST-5",
            "Остановка «Рыночная — север»",
            MARKET,
            streets[MARKET].line.project(i_mc) + 150.0,
            -1.0,
        ),
    ];
    let mut stop_platforms = Vec::new();
    for (id, name, si, s, side) in stops {
        let st = &streets[si];
        let dir = st.line.tangent_at(s);
        let platform = geom::intersect(
            &oriented_rect(st.walk(s, side), dir, 30.0, st.sw + 0.6),
            &layout.sidewalks,
        );
        let shelter = oriented_rect(st.line.offset_point(s, side * (st.cw + 2.6)), dir, 8.0, 1.6);
        add_obstacle(
            layout,
            format!("SHELTER-{id}"),
            ObstacleKind::Shelter,
            &shelter,
            0.0,
            2.7,
            None,
            None,
        );
        layout.landmarks.push((
            id.to_string(),
            "transit_stop".into(),
            name.to_string(),
            st.walk(s, side),
        ));
        stop_platforms.push((id, name, platform));
    }
    let kiosks = [
        (CENTRAL, s_wc - 140.0, 1.0),
        (CENTRAL, s_wc + 120.0, -1.0),
        (CENTRAL, s_mc - 140.0, 1.0),
        (CENTRAL, s_mc + 160.0, -1.0),
        (CENTRAL, s_ec + 150.0, 1.0),
        (CENTRAL, 150.0, -1.0),
    ];
    for (k, (si, s, side)) in kiosks.into_iter().enumerate() {
        let st = &streets[si];
        let k_region = oriented_rect(
            st.line.offset_point(s, side * (st.cw + st.sw - 1.7)),
            st.line.tangent_at(s),
            3.2,
            2.6,
        );
        add_obstacle(
            layout,
            format!("KIOSK-{}", k + 1),
            ObstacleKind::Kiosk,
            &k_region,
            0.0,
            3.0,
            None,
            Some("commercial"),
        );
    }
    let billboards = [
        (CENTRAL, 110.0, -1.0),
        (CENTRAL, s_mc + 40.0, 1.0),
        (MARKET, 120.0, 1.0),
    ];
    for (k, (si, s, side)) in billboards.into_iter().enumerate() {
        let st = &streets[si];
        let r = oriented_rect(
            st.line.offset_point(s, side * (st.cw + 1.6)),
            st.line.tangent_at(s),
            3.5,
            0.4,
        );
        add_obstacle(
            layout,
            format!("BILLBOARD-{}", k + 1),
            ObstacleKind::Billboard,
            &r,
            2.4,
            5.4,
            None,
            None,
        );
    }
    let north = &streets[NORTH];
    for k in 0..14 {
        let s = 60.0 + k as f64 * 95.0 + rng.range(-10.0, 10.0);
        let side = if k % 2 == 0 { 1.0 } else { -1.0 };
        let p = north.line.offset_point(s, side * (north.cw + 1.2));
        add_obstacle(
            layout,
            format!("TR-N{k:02}"),
            ObstacleKind::TreeCanopy,
            &disc(p, rng.range(2.8, 3.6), 16),
            2.8,
            9.0,
            None,
            None,
        );
    }
    // Площадь: памятник, павильоны и подпорная стенка.
    let monument = geom::intersect(
        &disc(
            Coord {
                x: plaza_c.x + 6.0,
                y: plaza_c.y - 4.0,
            },
            2.5,
            24,
        ),
        &plaza,
    );
    add_obstacle(
        layout,
        "MONUMENT-B6".into(),
        ObstacleKind::Other,
        &monument,
        0.0,
        7.0,
        Some("B6"),
        None,
    );
    for (k, off) in [[-38.0, 14.0], [28.0, 20.0]].iter().enumerate() {
        let r = geom::intersect(
            &oriented_rect(
                Coord {
                    x: plaza_c.x + off[0],
                    y: plaza_c.y + off[1],
                },
                Coord { x: 1.0, y: 0.1 },
                4.0,
                3.0,
            ),
            &plaza,
        );
        add_obstacle(
            layout,
            format!("KIOSK-P{}", k + 1),
            ObstacleKind::Kiosk,
            &r,
            0.0,
            3.2,
            Some("B6"),
            Some("commercial"),
        );
    }
    let wall = geom::intersect(
        &oriented_rect(
            Coord {
                x: plaza_c.x - 20.0,
                y: plaza_c.y - 22.0,
            },
            Coord { x: 1.0, y: 0.05 },
            22.0,
            0.6,
        ),
        &plaza,
    );
    add_obstacle(
        layout,
        "WALL-B6".into(),
        ObstacleKind::Wall,
        &wall,
        0.0,
        2.2,
        Some("B6"),
        None,
    );

    // --- Пешеходные зоны без пересечений ---
    let ground: Vec<&Region> = layout
        .obstacles
        .iter()
        .filter(|o| o.base_m <= 0.05)
        .map(|o| &o.region)
        .collect();
    let mut claims = Claims {
        claimed: geom::empty(),
        ground: geom::union_all(ground),
    };
    let carriage_all = geom::union_all(layout.carriageways.iter());
    let mut zones: Vec<ZoneDraft> = Vec::new();
    let push = |zones: &mut Vec<ZoneDraft>,
                id: String,
                name: String,
                kind,
                region: Region,
                block: Option<&str>,
                intensity| {
        if geom::area(&region) > 4.0 {
            zones.push(ZoneDraft {
                id,
                name,
                kind,
                region,
                block_id: block.map(str::to_string),
                intensity,
            });
        }
    };
    // Пешеходные переходы у перекрёстков и посреди кварталов.
    let mut cw_count = 0;
    let intersections = layout.intersections.clone();
    let mut crossings: Vec<(usize, f64)> = Vec::new();
    for (a, b, p) in &intersections {
        for (x, y) in [(*a, *b), (*b, *a)] {
            let st = &streets[x];
            let other = &streets[y];
            let s0 = st.line.project(*p);
            for dir in [-1.0, 1.0] {
                let s = s0 + dir * (other.cw + other.sw + 3.5);
                if s > 5.0 && s < st.line.length() - 5.0 {
                    crossings.push((x, s));
                }
            }
        }
    }
    crossings.push((CENTRAL, s_mid));
    crossings.push((CENTRAL, 0.5 * (s_mc + s_ec)));
    crossings.push((SOUTH, s_south));
    crossings.push((
        NORTH,
        north.line.project(Coord {
            x: 1250.0,
            y: 860.0,
        }),
    ));
    for (si, s) in crossings {
        let st = &streets[si];
        let rect = oriented_rect(
            st.line.point_at(s),
            st.line.tangent_at(s),
            4.0,
            2.0 * st.cw + 0.8,
        );
        let region = claims.take(&geom::intersect(&rect, &carriage_all));
        cw_count += 1;
        let intensity = if st.intensity == Intensity::High {
            Intensity::High
        } else {
            Intensity::Medium
        };
        push(
            &mut zones,
            format!("XW-{cw_count:02}"),
            format!("Переход через {}", st.name),
            ZoneKind::Crosswalk,
            region,
            None,
            intensity,
        );
    }
    for (id, name, platform) in stop_platforms {
        let r = claims.take(&platform);
        push(
            &mut zones,
            format!("STOP-{id}"),
            name.to_string(),
            ZoneKind::TransitStop,
            r,
            None,
            Intensity::High,
        );
    }
    for (k, (a, b, p)) in intersections.iter().enumerate() {
        let r = (streets[*a].cw + streets[*a].sw).max(streets[*b].cw + streets[*b].sw) + 7.0;
        let corner = claims.take(&geom::intersect(&disc(*p, r, 48), &layout.sidewalks));
        let intensity = if streets[*a].intensity == Intensity::High
            || streets[*b].intensity == Intensity::High
        {
            Intensity::High
        } else {
            Intensity::Medium
        };
        push(
            &mut zones,
            format!("IX-{:02}", k + 1),
            format!("Перекрёсток {} / {}", streets[*a].name, streets[*b].name),
            ZoneKind::Intersection,
            corner,
            None,
            intensity,
        );
    }
    let plaza_zone = claims.take(&plaza);
    push(
        &mut zones,
        "PLZ-B6".into(),
        "Пешеходная площадь".into(),
        ZoneKind::Plaza,
        plaza_zone,
        Some("B6"),
        Intensity::High,
    );
    let fp = claims.take(&fountain_plaza);
    push(
        &mut zones,
        "PLZ-B3".into(),
        "Площадка у фонтана".into(),
        ZoneKind::Plaza,
        fp,
        Some("B3"),
        Intensity::Medium,
    );
    let pp = claims.take(&park_paths);
    push(
        &mut zones,
        "PARK-B3".into(),
        "Дорожки сквера".into(),
        ZoneKind::ParkPath,
        pp,
        Some("B3"),
        Intensity::Low,
    );
    let ww = claims.take(&walkway);
    push(
        &mut zones,
        "PASS-B2".into(),
        "Сквозной проход".into(),
        ZoneKind::Passage,
        ww,
        Some("B2"),
        Intensity::Medium,
    );
    if let Some(pz) = layout.regions.get("b1_passage").cloned() {
        let r = claims.take(&pz);
        push(
            &mut zones,
            "PASS-B1".into(),
            "Проход под аркой".into(),
            ZoneKind::Passage,
            r,
            Some("B1"),
            Intensity::Medium,
        );
    }
    for (key, id, name, block) in [
        ("b1_court", "CRT-B1", "Двор с аркой", "B1"),
        ("b9_court", "CRT-B9", "Замкнутый двор", "B9"),
        ("b5_yard", "YARD-B5", "Двор у башен", "B5"),
    ] {
        if let Some(r) = layout.regions.get(key).cloned() {
            let r = claims.take(&r);
            push(
                &mut zones,
                id.into(),
                name.into(),
                if key == "b5_yard" {
                    ZoneKind::Yard
                } else {
                    ZoneKind::Courtyard
                },
                r,
                Some(block),
                Intensity::Low,
            );
        }
    }
    // Тротуары по парам (улица, квартал).
    let blocks = layout.blocks.clone();
    for st in &streets {
        let own = geom::intersect(
            &geom::subtract(&st.line.band(st.cw + st.sw), &carriage_all),
            &layout.sidewalks,
        );
        for b in &blocks {
            let near = geom::intersect(&own, &outset(&b.region, st.sw + 0.6));
            let r = claims.take(&near);
            push(
                &mut zones,
                format!("SW-{}-{}", st.id, b.id),
                format!("Тротуар: {} ({})", st.name, b.name),
                ZoneKind::Sidewalk,
                r,
                Some(b.id),
                st.intensity,
            );
        }
        let rest = claims.take(&own);
        push(
            &mut zones,
            format!("SW-{}-edge", st.id),
            format!("Тротуар: {} (край района)", st.name),
            ZoneKind::Sidewalk,
            rest,
            None,
            st.intensity,
        );
    }
    layout.zones = zones;

    // Разделительная полоса проспекта (только подложка).
    let crosswalks: Vec<&Region> = layout
        .zones
        .iter()
        .filter(|z| z.kind == ZoneKind::Crosswalk)
        .map(|z| &z.region)
        .collect();
    let median = geom::subtract(
        &geom::intersect(&central.line.band(1.2), &layout.carriageways[CENTRAL]),
        &outset(&geom::union_all(crosswalks), 1.0),
    );
    layout.medians.push(median);
    layout.landmarks.push((
        "PLAZA".into(),
        "plaza".into(),
        "Пешеходная площадь".into(),
        plaza_c,
    ));
    layout
        .landmarks
        .push(("PARK".into(), "park".into(), "Сквер".into(), park_c));
}

fn intersection_point(layout: &Layout, a: usize, b: usize) -> Coord<f64> {
    layout
        .intersections
        .iter()
        .find(|(x, y, _)| (*x == a && *y == b) || (*x == b && *y == a))
        .map(|(_, _, p)| *p)
        .unwrap_or_else(|| layout.streets[a].line.point_at(0.0))
}

/// Параметр точки пересечения улиц `a` и `b` вдоль улицы `a`.
pub fn s_at(layout: &Layout, a: usize, b: usize) -> f64 {
    layout.streets[a]
        .line
        .project(intersection_point(layout, a, b))
}
