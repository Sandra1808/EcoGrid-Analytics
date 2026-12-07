# Auditoría y prueba del modelo JOBLIB

## Resultado

Prueba funcional con limitación de compatibilidad. El servicio de predicción de FastAPI puede cargar el artefacto JOBLIB y generar predicciones, y sus resultados coincidieron con el modelo JSON en la comparación controlada. Sin embargo, la versión original registrada en el notebook, XGBoost 3.4.1, requiere Python 3.12 o posterior y no se pudo instalar en el único entorno disponible, Python 3.11.9. Por esa razón, JSON sigue siendo el modelo predeterminado y recomendado.

## Auditoría inicial

Antes de modificar el servicio, `DailyPredictionService._get_model` siempre creaba un `XGBRegressor` y llamaba `load_model()` sobre la ruta de `PREDICTION_MODEL_PATH`. La ruta predeterminada era `models/modelo_xgboost_demanda.json`; cambiar la variable a un archivo JOBLIB no bastaba porque el cargador esperaba formato JSON.

El modelo JOBLIB de origen se encuentra en `src/models/modelo_xgboost_demanda - copia.joblib`. El artefacto JSON de EcoGrid_API está en `models/modelo_xgboost_demanda.json`. El JSON no fue modificado.

El notebook registra XGBoost 3.4.1 y pandas 2.2.3, y guarda `production_model` con `joblib.dump`. No registra versiones de Python, joblib, NumPy o scikit-learn del entorno original en sus salidas visibles.

## Cambio implementado

El cargador acepta las extensiones `.json` y `.joblib`:

- JSON se carga con `XGBRegressor.load_model()`.
- JOBLIB se carga con `joblib.load()`.
- Se valida que el objeto implemente `predict()`.
- Si el modelo incluye nombres de features, se verifica que coincidan exactamente y en el mismo orden con las 12 columnas que genera el servicio.
- Una extensión distinta o un orden de columnas incompatible produce un error explícito.

`joblib` ya figuraba como dependencia del proyecto; no se añadió ninguna dependencia. No se cambió la ruta predeterminada del `.env.example`, que sigue apuntando al JSON.

Para probar el JOBLIB desde la raíz de EcoGrid_API, se puede configurar localmente `PREDICTION_MODEL_PATH` con la ruta relativa `../../models/modelo_xgboost_demanda - copia.joblib`. La ruta es relativa a la carpeta EcoGrid_API. No se copió ni movió el artefacto original.

JOBLIB utiliza deserialización pickle: cargar únicamente artefactos de confianza. Además, el formato serializado de XGBoost puede depender de la versión; para intercambiar modelos a largo plazo se recomienda conservar el JSON del Booster como formato portable.

## Versiones y compatibilidad

Entorno aislado usado, existente en `src/api/EcoGrid_API/.venv`:

- Python 3.11.9
- XGBoost 3.2.0
- joblib 1.6.0
- NumPy 2.4.6
- scikit-learn 1.9.1
- pandas 3.1.1
- FastAPI 0.165.0
- Uvicorn 0.54.0

La consulta de resolución de paquetes para `xgboost==3.4.1` en Python 3.11 fue rechazada por `Requires-Python >=3.12`. No se encontró un ejecutable Python 3.12 instalado en el equipo, por lo que la prueba con la versión de entrenamiento exacta queda pendiente.

El JOBLIB sí cargó con XGBoost 3.2.0, pero XGBoost emitió una advertencia de que el objeto serializado puede haber sido generado por una versión anterior/diferente y recomienda volver a exportarlo desde aquella versión. Esto hace que el resultado actual sea evidencia funcional, no certificación de compatibilidad para cualquier entorno.

## Comparación controlada

Se usaron exactamente las mismas 24 filas y las mismas 12 columnas, en este orden: variables horarias y cíclicas, `lag_24h` y `lag_168h`.

- Predicciones JOBLIB: 24; todas finitas.
- Predicciones JSON: 24; todas finitas.
- Diferencia absoluta máxima: 0.0.
- Diferencia absoluta media: 0.0.
- Tolerancia `rtol=1e-6`, `atol=1e-6`: aprobada.

La comparación usó entradas deterministas de prueba, no una evaluación de precisión predictiva sobre datos reales.

## Prueba de integración sin Oracle

Las pruebas del servicio simulan las respuestas HTTP de Spring, cargan el artefacto JOBLIB real y ejecutan la lógica de predicción de 24 horas. No se arranca APScheduler ni se llama a `persist_to_oracle`; la API key y las llamadas a Spring quedan simuladas en la prueba existente.

Prueba ejecutada: `python -B -m unittest tests.test_prediction_service -v` desde EcoGrid_API. Resultado: 3 pruebas correctas. No se ejecutó el test de Oracle en vivo y no se escribió en Oracle.

## Decisión de modelo

- Ruta predeterminada y recomendada: `src/api/EcoGrid_API/models/modelo_xgboost_demanda.json`.
- Ruta del JOBLIB de origen probado: `src/models/modelo_xgboost_demanda - copia.joblib`.
- El JSON se conserva sin cambios.
- JOBLIB queda soportado como opción local configurable, pero no se promueve a predeterminado hasta validar con Python 3.12 y XGBoost 3.4.1, y acordar versiones reproducibles del equipo.
