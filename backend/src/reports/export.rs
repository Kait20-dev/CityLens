use std::fmt::Write;

use axum::{
    http::header,
    response::{IntoResponse, Response},
};
use serde_json::Value;

use crate::{ApiError, ApiResult};

const METRICS: [(&str, &str, &str); 17] = [
    ("mean_occupancy_people", "Средняя заполняемость", "чел."),
    (
        "peak_occupancy_people",
        "Пиковая заполняемость зоны",
        "чел.",
    ),
    (
        "flow_per_min",
        "Интенсивность потока",
        "пересечений/мин зоны",
    ),
    (
        "flow_per_min_per_m",
        "Удельная интенсивность",
        "пересечений/(мин·м)",
    ),
    ("mean_density_per_m2", "Средняя плотность", "чел./м²"),
    ("peak_density_per_m2", "Пиковая плотность", "чел./м²"),
    ("occupancy_score", "Балл загруженности", "1–10"),
    ("forward_crossings", "Прямые пересечения", "события"),
    ("backward_crossings", "Обратные пересечения", "события"),
    ("observed_zone_seconds", "Наблюдавшееся время зон", "зоно-с"),
    ("expected_zone_seconds", "Ожидаемое время зон", "зоно-с"),
    ("observation_fraction", "Полнота наблюдения", "доля"),
    (
        "valid_observation_fraction",
        "Доля валидных наблюдений",
        "доля",
    ),
    ("visibility_coverage", "Оценка видимости", "доля"),
    ("data_quality", "Качество данных", ""),
    (
        "elevated_density_zone_seconds",
        "Время повышенной плотности",
        "зоно-с",
    ),
    (
        "metric_area_zone_seconds",
        "Опора расчёта плотности",
        "м²·с",
    ),
];

fn text(v: &Value) -> &str {
    v.as_str().unwrap_or("")
}

fn all(v: &Value) -> impl Iterator<Item = &Value> {
    v.as_array().into_iter().flatten()
}

fn label(v: &Value) -> String {
    if v.is_null() {
        "Нет данных".into()
    } else if let Some(s) = v.as_str() {
        s.into()
    } else if let Some(f) = v.as_f64() {
        format!("{f:.3}")
    } else {
        v.to_string()
    }
}

fn html(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}

fn markdown(text: &str) -> String {
    let escaped = html(text);
    escaped
        .replace('\\', "\\\\")
        .replace('|', "\\|")
        .replace('[', "\\[")
        .replace(']', "\\]")
        .replace('`', "\\`")
        .replace('*', "\\*")
        .replace('_', "\\_")
        .replace(['\n', '\r'], " ")
}

fn csv_cell(value: &str, protect_formula: bool) -> String {
    let dangerous = protect_formula && value.trim_start().starts_with(['=', '+', '-', '@']);
    format!(
        "\"{}{}\"",
        if dangerous { "'" } else { "" },
        value.replace('"', "\"\"")
    )
}

fn csv(document: &Value) -> String {
    let a = &document["analysis"];
    let mut out = String::new();
    let mut header = vec![
        "scope",
        "camera_id",
        "zone_id",
        "interval_start",
        "interval_end",
        "synthetic",
    ];
    header.extend(METRICS.iter().map(|(key, _, _)| *key));
    writeln!(out, "{}", header.join(",")).unwrap();
    let mut write =
        |scope: &str, camera: &str, zone: &str, start: &Value, end: &Value, m: &Value| {
            let mut fields = [scope, camera, zone, text(start), text(end)]
                .into_iter()
                .map(|v| csv_cell(v, true))
                .collect::<Vec<_>>();
            fields.push(a["synthetic"].to_string());
            fields.extend(METRICS.iter().map(|(key, _, _)| match &m[*key] {
                Value::Null => String::new(),
                Value::String(s) => csv_cell(s, true),
                n => n.to_string(),
            }));
            writeln!(out, "{}", fields.join(",")).unwrap();
        };
    write(
        "total",
        "",
        "",
        &a["interval_start"],
        &a["interval_end"],
        &a["metrics"],
    );
    write(
        "previous",
        "",
        "",
        &a["previous_interval_start"],
        &a["previous_interval_end"],
        &a["previous_metrics"],
    );
    for bucket in all(&a["series"]) {
        write(
            "hour",
            "",
            "",
            &bucket["interval_start"],
            &bucket["interval_end"],
            &bucket["metrics"],
        );
    }
    for camera in all(&a["cameras"]) {
        let id = text(&camera["camera_id"]);
        write(
            "camera",
            id,
            "",
            &a["interval_start"],
            &a["interval_end"],
            &camera["metrics"],
        );
        for zone in all(&camera["zones"]) {
            write(
                "zone",
                id,
                text(&zone["zone_id"]),
                &a["interval_start"],
                &a["interval_end"],
                &zone["metrics"],
            );
        }
    }
    out
}

fn readable(document: &Value, as_html: bool) -> String {
    let sections = &document["sections"];
    let a = &document["analysis"];
    let e = if as_html { html } else { markdown };
    let mut out = if as_html {
        String::from("<!doctype html><html lang=\"ru\"><meta charset=\"utf-8\"><title>CityLens — аналитический отчёт</title><style>body{font:15px system-ui;max-width:54rem;margin:2rem auto;padding:0 1rem;color:#142238}table{width:100%;border-collapse:collapse}th,td{border-bottom:1px solid #bac5d2;text-align:left;padding:.45rem}h2{break-after:avoid}tr{break-inside:avoid}@media print{body{max-width:none;margin:0;padding:0}}</style><body>")
    } else {
        String::new()
    };
    let heading = |out: &mut String, title: &str| {
        if as_html {
            writeln!(out, "<h2>{}</h2>", e(title)).unwrap();
        } else {
            writeln!(out, "\n## {}\n", e(title)).unwrap();
        }
    };
    let line = |out: &mut String, item: &str| {
        if as_html {
            writeln!(out, "<p>{}</p>", e(item)).unwrap();
        } else {
            writeln!(out, "{}\n", e(item)).unwrap();
        }
    };
    heading(&mut out, "CityLens — аналитический отчёт");
    line(
        &mut out,
        &format!(
            "Период (UTC) {} — {}",
            text(&a["interval_start"]),
            text(&a["interval_end"])
        ),
    );
    if a["synthetic"] == true {
        line(&mut out, "Синтетические данные MOCK.");
    }
    if let Some(reason) = document["generation"]["fallback_reason"].as_str() {
        line(
            &mut out,
            &format!("Использован детерминированный текст. Статус модели — {reason}."),
        );
    }
    heading(&mut out, "Резюме");
    line(&mut out, text(&sections["summary"]));
    heading(&mut out, "Основные показатели");
    if as_html {
        out.push_str("<table><thead><tr><th>Показатель</th><th>Значение</th><th>Единицы</th></tr></thead><tbody>");
    } else {
        out.push_str("| Показатель | Значение | Единицы |\n| --- | --- | --- |\n");
    }
    for (key, name, unit) in METRICS {
        let val = e(&label(&a["metrics"][key]));
        if as_html {
            writeln!(
                out,
                "<tr><th>{}</th><td>{val}</td><td>{}</td></tr>",
                e(name),
                e(unit)
            )
            .unwrap();
        } else {
            writeln!(out, "| {} | {val} | {} |", e(name), e(unit)).unwrap();
        }
    }
    if as_html {
        out.push_str("</tbody></table>");
    }
    heading(&mut out, "Проблемные участки и часы");
    if all(&a["anomalies"]).count() == 0 {
        line(&mut out, "Поддержанных данными отклонений не обнаружено.");
    }
    for anomaly in all(&a["anomalies"]) {
        line(
            &mut out,
            &format!(
                "{} · камера {} · {} — {}. {}",
                text(&anomaly["kind"]),
                text(&anomaly["camera_id"]),
                text(&anomaly["interval_start"]),
                text(&anomaly["interval_end"]),
                anomaly["evidence"]
            ),
        );
    }
    for hour in all(&a["peak_hours"]) {
        line(
            &mut out,
            &format!(
                "Час {} UTC · {} пересечений за мин зоны.",
                text(&hour["interval_start"]),
                label(&hour["flow_per_min"])
            ),
        );
    }
    heading(&mut out, "Динамика и качество данных");
    let comparison = &a["comparison"];
    if comparison["status"] == "insufficient_data" {
        line(
            &mut out,
            "Недостаточно сопоставимых данных о предыдущем периоде.",
        );
    } else {
        for (key, name) in [
            ("flow_change_pct", "Поток"),
            ("occupancy_change_pct", "Заполняемость"),
            ("density_change_pct", "Плотность"),
        ] {
            line(
                &mut out,
                &format!("{name}, изменение в % — {}", label(&comparison[key])),
            );
        }
    }
    line(
        &mut out,
        &format!(
            "Камер с недостаточным наблюдением — {}. Повышенная плотность — {} камеро-часов.",
            a["insufficient_cameras"], a["high_density_camera_hours"]
        ),
    );
    for (key, title) in [
        ("hypotheses", "Гипотезы"),
        ("recommendations", "Дальнейшее обследование"),
        ("limitations", "Ограничения"),
    ] {
        heading(&mut out, title);
        for item in all(&sections[key]) {
            line(
                &mut out,
                item.as_str().unwrap_or_else(|| text(&item["text"])),
            );
        }
    }
    heading(&mut out, "Методика");
    if let Some(method) = a["methodology"].as_object() {
        for (key, value) in method {
            line(&mut out, &format!("{} — {}", key, label(value)));
        }
    }
    if as_html {
        out.push_str("</body></html>");
    }
    out
}

pub(super) fn render(format: &str, document: &Value) -> ApiResult<Response> {
    let (media, body) = match format {
        "json" => ("application/json; charset=utf-8", document.to_string()),
        "csv" => ("text/csv; charset=utf-8", csv(document)),
        "markdown" | "md" => ("text/markdown; charset=utf-8", readable(document, false)),
        "html" => ("text/html; charset=utf-8", readable(document, true)),
        _ => return Err(ApiError::missing("Unknown export format")),
    };
    let suffix = if format == "markdown" { "md" } else { format };
    Ok((
        [
            (header::CONTENT_TYPE, media.to_owned()),
            (
                header::CONTENT_DISPOSITION,
                format!("attachment; filename=\"citylens-report.{suffix}\""),
            ),
            (header::X_CONTENT_TYPE_OPTIONS, "nosniff".to_owned()),
            (
                header::CONTENT_SECURITY_POLICY,
                "default-src 'none'; style-src 'unsafe-inline'; sandbox".to_owned(),
            ),
        ],
        body,
    )
        .into_response())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn report_text_escapes_untrusted_identifiers() {
        let report = json!({
            "analysis":{
                "anomalies":[{"kind":"observation_quality","camera_id":"<script>alert(1)</script>"}],
                "cameras":[{"camera_id":"=1+1"}]
            }
        });
        let page = readable(&report, true);
        assert!(page.contains("&lt;script&gt;"));
        assert!(!page.contains("<script>"));
        assert!(!readable(&report, false).contains("<script>"));
        assert!(csv(&report).contains("\"'=1+1\""));
    }
}
