use std::collections::HashMap;

use jsonschema::{Draft, Retrieve, Uri, Validator};
use serde_json::{json, Value};

use crate::{ApiError, ApiResult};

const BASE: &str = "https://schemas.citylens.invalid/";

macro_rules! contract {
    ($name:literal) => {
        (
            $name,
            include_str!(concat!("../../contracts/schemas/", $name, ".schema.json")),
        )
    };
}

struct Contracts;
impl Retrieve for Contracts {
    fn retrieve(
        &self,
        uri: &Uri<String>,
    ) -> Result<Value, Box<dyn std::error::Error + Send + Sync>> {
        let path = uri
            .as_str()
            .strip_prefix(BASE)
            .and_then(|path| path.strip_suffix(".schema.json"));
        let files = [
            contract!("camera"),
            contract!("zone"),
            contract!("event"),
            contract!("telemetry"),
            contract!("visibility"),
            contract!("geometry"),
            contract!("occupancy"),
            contract!("worker"),
        ];
        for (name, source) in files {
            if Some(name) == path {
                return Ok(serde_json::from_str(source)?);
            }
        }
        Err("Unknown CityLens schema".into())
    }
}

pub struct Schemas(HashMap<&'static str, Validator>);

impl Schemas {
    pub fn load() -> Result<Self, Box<dyn std::error::Error + Send + Sync>> {
        let mut validators = HashMap::new();
        for (name, reference) in [
            ("camera", "camera.schema.json"),
            ("camera_create", "camera.schema.json#/$defs/CameraCreate"),
            ("camera_patch", "camera.schema.json#/$defs/CameraPatch"),
            ("zone", "zone.schema.json"),
            ("event", "event.schema.json"),
            ("telemetry", "telemetry.schema.json"),
            ("visibility", "visibility.schema.json"),
            ("geometry", "geometry.schema.json"),
            ("occupancy", "occupancy.schema.json"),
            ("worker", "worker.schema.json"),
        ] {
            let validator = jsonschema::options()
                .with_draft(Draft::Draft202012)
                .with_retriever(Contracts)
                .should_validate_formats(true)
                .build(&json!({"$ref": format!("{BASE}{reference}")}))?;
            validators.insert(name, validator);
        }
        Ok(Self(validators))
    }

    pub fn check(&self, name: &str, value: &Value) -> ApiResult<()> {
        self.0[name].validate(value).map_err(|error| {
            ApiError::bad(&format!(
                "Invalid {name} payload at {}",
                error.instance_path
            ))
        })
    }
}
