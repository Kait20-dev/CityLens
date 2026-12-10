use std::{future::Future, pin::Pin, time::Duration};

use reqwest::{Client, Url};
use serde::Deserialize;
use serde_json::{json, Value};

use crate::StartupError;

const RESPONSE_BYTES: usize = 32_768;
const INPUT_BYTES: usize = 12_288;

const INSTRUCTIONS: &str = "Select possible topics for a transport analyst from the supplied aggregate evidence. Do not compute new numbers or claim causes. Return only a JSON object with one field, topics: an array of up to three distinct strings chosen from allowed_topics. Return an empty array if none apply. Do not include names, prose or other keys.";

#[derive(Clone, Copy, PartialEq, Eq, Deserialize)]
#[serde(rename_all = "snake_case")]
pub(super) enum Topic {
    HighFlow,
    SustainedDensity,
    FlowChange,
    ObservationQuality,
    ComputeCapacity,
}

impl Topic {
    pub fn id(self) -> &'static str {
        match self {
            Self::HighFlow => "high_flow",
            Self::SustainedDensity => "sustained_density",
            Self::FlowChange => "flow_change",
            Self::ObservationQuality => "observation_quality",
            Self::ComputeCapacity => "compute_capacity",
        }
    }

    pub fn hypothesis(self) -> &'static str {
        match self {
            Self::HighFlow | Self::FlowChange => "На динамику могли повлиять изменения расписания, маршрутов или локальные события. Подтверждение требует независимых данных.",
            Self::SustainedDensity => "Длительная повышенная плотность может быть связана с ожиданием или ограничением полезной ширины прохода. По агрегатам причину установить нельзя.",
            Self::ObservationQuality => "Пропуски наблюдения могут быть связаны с доступностью камеры, освещением или перекрытиями. Требуется техническая проверка.",
            Self::ComputeCapacity => "Расхождение целевой и фактической частот может быть связано с ресурсами узла или поступлением кадров. Показатель сам по себе причину не устанавливает.",
        }
    }

    pub fn recommendation(self) -> &'static str {
        match self {
            Self::HighFlow | Self::FlowChange => "Сопоставить тот же час в другие дни, проверить расписания и провести ручной контроль потока.",
            Self::SustainedDensity => "Обследовать проход в указанные часы, вручную проверить заполняемость и эффективную ширину.",
            Self::ObservationQuality => "Проверить часы недоступности, ракурс, условия наблюдения и журналы камеры.",
            Self::ComputeCapacity => "Сопоставить телеметрию Engine с использованием ресурсов и задержками источника.",
        }
    }
}

pub(super) const TOPICS: [Topic; 5] = [
    Topic::ObservationQuality,
    Topic::SustainedDensity,
    Topic::HighFlow,
    Topic::FlowChange,
    Topic::ComputeCapacity,
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Selection {
    topics: Vec<Topic>,
}

pub(super) type ProviderResult = Result<String, &'static str>;

pub(super) trait Provider: Send + Sync {
    fn name(&self) -> &'static str;
    fn choose<'a>(
        &'a self,
        context: &'a Value,
    ) -> Pin<Box<dyn Future<Output = ProviderResult> + Send + 'a>>;
}

enum Driver {
    Mock,
    Ollama,
    OpenAi,
}

struct Model {
    driver: Driver,
    client: Client,
    endpoint: Option<Url>,
    model: String,
    key: Option<String>,
}

impl Model {
    async fn request(&self, context: &Value) -> ProviderResult {
        let prompt = context.to_string();
        if prompt.len() > INPUT_BYTES {
            return Err("context_limit");
        }
        if matches!(self.driver, Driver::Mock) {
            let topic = context["allowed_topics"]
                .as_array()
                .and_then(|list| list.first());
            return Ok(
                json!({"topics":topic.into_iter().collect::<Vec<_>>().as_slice()}).to_string(),
            );
        }
        let messages =
            json!([{"role":"system","content":INSTRUCTIONS},{"role":"user","content":prompt}]);
        let payload = match self.driver {
            Driver::Ollama => json!({
                "model":self.model,"messages":messages,"stream":false,"format":"json",
                "options":{"temperature":0,"num_predict":192}
            }),
            Driver::OpenAi => json!({
                "model":self.model,"messages":messages,"stream":false,
                "response_format":{"type":"json_object"},"temperature":0,"max_tokens":192
            }),
            Driver::Mock => unreachable!(),
        };
        let mut req = self
            .client
            .post(self.endpoint.clone().expect("configured endpoint"))
            .json(&payload);
        if let Some(key) = &self.key {
            req = req.bearer_auth(key);
        }
        let mut response = req.send().await.map_err(|e| {
            if e.is_timeout() {
                "timeout"
            } else {
                "unavailable"
            }
        })?;
        if !response.status().is_success() {
            return Err("unavailable");
        }
        let mut data = Vec::new();
        while let Some(part) = response.chunk().await.map_err(|e| {
            if e.is_timeout() {
                "timeout"
            } else {
                "unavailable"
            }
        })? {
            if data.len() + part.len() > RESPONSE_BYTES {
                return Err("response_limit");
            }
            data.extend(part);
        }
        let value: Value = serde_json::from_slice(&data).map_err(|_| "invalid_response")?;
        let text = match self.driver {
            Driver::Ollama => &value["message"]["content"],
            Driver::OpenAi => &value["choices"][0]["message"]["content"],
            Driver::Mock => unreachable!(),
        };
        Ok(text.as_str().ok_or("invalid_response")?.to_owned())
    }
}

impl Provider for Model {
    fn name(&self) -> &'static str {
        match self.driver {
            Driver::Mock => "mock",
            Driver::Ollama => "ollama",
            Driver::OpenAi => "openai",
        }
    }

    fn choose<'a>(
        &'a self,
        context: &'a Value,
    ) -> Pin<Box<dyn Future<Output = ProviderResult> + Send + 'a>> {
        Box::pin(self.request(context))
    }
}

pub(super) fn configured(
    kind: &str,
    model: String,
    url: Option<String>,
    key: Option<String>,
    timeout: Duration,
) -> Result<Option<Box<dyn Provider>>, StartupError> {
    let (driver, default, suffix) = match kind {
        "deterministic" => return Ok(None),
        "mock" => (Driver::Mock, "", ""),
        "ollama" => (Driver::Ollama, "http://127.0.0.1:11434/", "api/chat"),
        "openai" => (
            Driver::OpenAi,
            "https://api.openai.com/v1/",
            "chat/completions",
        ),
        _ => {
            return Err("Invalid report provider; use deterministic, mock, ollama or openai".into())
        }
    };
    let endpoint = if matches!(driver, Driver::Mock) {
        None
    } else {
        if model.trim().is_empty() || model.len() > 200 {
            return Err("Report model is required".into());
        }
        let base = url.unwrap_or_else(|| default.to_owned());
        let base = Url::parse(&format!("{}/", base.trim_end_matches('/')))?;
        if !matches!(base.scheme(), "http" | "https")
            || base.host().is_none()
            || !base.username().is_empty()
            || base.password().is_some()
            || base.query().is_some()
            || base.fragment().is_some()
        {
            return Err("Invalid report provider URL".into());
        }
        Some(base.join(suffix)?)
    };
    let client = Client::builder()
        .timeout(timeout)
        .redirect(reqwest::redirect::Policy::none())
        .build()?;
    Ok(Some(Box::new(Model {
        driver,
        client,
        endpoint,
        model,
        key,
    })))
}

pub(super) fn interpret(text: &str, allowed: &[Topic]) -> Result<Vec<Topic>, &'static str> {
    if text.len() > RESPONSE_BYTES {
        return Err("response_limit");
    }
    let choice: Selection = serde_json::from_str(text).map_err(|_| "invalid_response")?;
    if choice.topics.len() > 3
        || choice
            .topics
            .iter()
            .enumerate()
            .any(|(i, t)| !allowed.contains(t) || choice.topics[..i].contains(t))
    {
        return Err("invalid_response");
    }
    Ok(choice.topics)
}

pub(super) fn context(summary: &Value, allowed: &[Topic]) -> Value {
    // Whitelist only numerical aggregate fields. Names, IDs, periods, positions,
    // free-form input and private camera configuration never enter the prompt.
    let mut metrics = serde_json::Map::new();
    for field in [
        "mean_occupancy_people",
        "flow_per_min",
        "mean_density_per_m2",
        "flow_per_min_per_m",
        "occupancy_score",
        "observation_fraction",
        "valid_observation_fraction",
    ] {
        if let Some(number) = summary["metrics"][field].as_f64() {
            metrics.insert(field.to_owned(), json!(number));
        }
    }
    json!({"metrics":metrics,"allowed_topics":allowed.iter().map(|t| t.id()).collect::<Vec<_>>()})
}
