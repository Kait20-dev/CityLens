//! Ошибки библиотеки покрытия.

use thiserror::Error;

/// Ошибки построения модели и расчёта покрытия.
#[derive(Debug, Error, Clone, PartialEq)]
pub enum CoverageError {
    /// Координата не является конечным числом.
    #[error("non-finite coordinate in {context}")]
    NonFiniteCoordinate { context: String },
    /// Полигон вырожден: меньше трёх различных вершин или нулевая площадь.
    #[error("degenerate polygon in {context}")]
    DegeneratePolygon { context: String },
    /// Полигон невалиден (самопересечения, неправильные кольца) и не был исправлен.
    #[error("invalid polygon in {context}: {reason}")]
    InvalidPolygon { context: String, reason: String },
    /// Недопустимый параметр камеры.
    #[error("invalid camera {camera_id}: {reason}")]
    InvalidCamera { camera_id: String, reason: String },
    /// Пространственно несогласованная модель района.
    #[error("inconsistent district: {0}")]
    InconsistentDistrict(String),
    /// Ссылка на несуществующий объект.
    #[error("unknown {kind} id: {id}")]
    UnknownId { kind: &'static str, id: String },
    /// Повтор идентификатора.
    #[error("duplicate {kind} id: {id}")]
    DuplicateId { kind: &'static str, id: String },
    /// Вырожденная или необратимая матрица.
    #[error("singular matrix: {0}")]
    SingularMatrix(String),
    /// Недопустимый параметр модели.
    #[error("invalid model parameter: {0}")]
    InvalidParameter(String),
    /// Ошибка сериализации.
    #[error("serialization: {0}")]
    Serialization(String),
}

pub type Result<T> = std::result::Result<T, CoverageError>;

impl From<serde_json::Error> for CoverageError {
    fn from(value: serde_json::Error) -> Self {
        CoverageError::Serialization(value.to_string())
    }
}
