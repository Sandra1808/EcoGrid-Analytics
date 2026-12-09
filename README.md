# EcoGrid Analytics

Aplicación de analítica energética que integra datos de fuentes públicas,
Oracle y un modelo de aprendizaje automático para consultar la demanda
eléctrica y sus predicciones desde un dashboard.

## Equipo

- Sandra González Guridi: ML, MLOps y frontend.
- Ángel García-Page Rodríguez: coordinación, integración y arquitectura.
- Alexander Beltran Ferreres: backend y base de datos.

## Arquitectura

- **FastAPI:** obtiene y transforma datos, gestiona el planificador y ejecuta el
  modelo de predicción.
- **Spring Boot:** ofrece las operaciones de autenticación y consulta, y recibe
  las predicciones generadas por FastAPI.
- **Oracle:** almacena los datos y las predicciones.
- **Dashboard:** permite iniciar sesión y visualizar la información.

Esta guía está dirigida al arranque local en Windows con una base de pruebas
autorizada. No describe una instalación de producción.

## 1. Requisitos

- Windows 10 u 11 y PowerShell.
- [Git para Windows](https://git-scm.com/downloads/win), si se va a clonar el
  repositorio.
- JDK 17, por ejemplo [Eclipse Temurin](https://adoptium.net/temurin/releases/).
- [Python para Windows](https://www.python.org/downloads/windows/) 3.11 o 3.12,
  versiones recomendadas por la API.
- Acceso a la base Oracle de pruebas, sus credenciales y su wallet; una cuenta
  de usuario para el dashboard.
- Conexión a Internet para las fuentes de datos y la descarga inicial de
  dependencias Python y Maven.

El proyecto incluye Maven Wrapper. No hace falta instalar Maven ni IntelliJ.
Las dependencias Python no están completamente fijadas: el modelo y las
versiones de sus librerías deben ser compatibles. Los modelos Joblib solo deben
cargarse si proceden de una fuente de confianza.

## 2. Obtener el proyecto

Descarga o clona la revisión indicada por el equipo:

```powershell
git clone https://github.com/Sandra1808/EcoGrid-Analytics.git
Set-Location .\EcoGrid-Analytics
```

Si el repositorio es privado, es necesario tener acceso. Selecciona la rama,
etiqueta o commit facilitados para la entrega. Los comandos siguientes se
ejecutan desde la raíz del proyecto.

Comprueba que estos archivos existen:

```powershell
Test-Path .\iniciar_ecogrid.ps1
Test-Path .\start_ecogrid_api.ps1
Test-Path .\src\script\start_dashboard.py
Test-Path .\src\dashboard\index.html
Test-Path .\src\api\backend\mvnw.cmd
Test-Path .\src\api\EcoGrid_API\scripts\start_spring_boot.ps1
Test-Path .\src\api\EcoGrid_API\requirements.txt
Test-Path .\src\api\EcoGrid_API\.env.example
```

Todos deben devolver `True`.

## 3. Configurar Java

En PowerShell, establece `JAVA_HOME` con la ruta real de la carpeta del JDK 17,
sin incluir `\bin`:

```powershell
$env:JAVA_HOME = 'C:\ruta\real\del\jdk-17'
Test-Path "$env:JAVA_HOME\bin\javac.exe"
& "$env:JAVA_HOME\bin\java.exe" -version
```

La comprobación debe devolver `True` y mostrar Java 17. La asignación anterior
solo dura mientras esa ventana esté abierta: ejecuta el lanzador desde ella.
Si `JAVA_HOME` ya está configurado correctamente de forma permanente, basta con
comprobarlo.

## 4. Preparar Python

Comprueba que Python 3.12 está instalado:

```powershell
py -3.12 --version
```

Si `src\api\EcoGrid_API\.venv` **no existe**, créalo e instala las dependencias:

```powershell
py -3.12 -m venv .\src\api\EcoGrid_API\.venv
.\src\api\EcoGrid_API\.venv\Scripts\python.exe -m pip install -r .\src\api\EcoGrid_API\requirements.txt
.\src\api\EcoGrid_API\.venv\Scripts\python.exe -m pip check
```

No borres ni recrees un entorno existente sin comprobarlo. Si la instalación
falla, corrige el error y vuelve a instalar las dependencias antes de arrancar.
No hace falta activar el entorno para ejecutar estos comandos. La instalación
de dependencias, por sí sola, no garantiza la compatibilidad con el modelo.

## 5. Configurar Oracle y `.env`

Solicita al responsable las credenciales de la **base de pruebas autorizada**
y el wallet por un canal privado. Guarda el wallet fuera del repositorio. La
conexión de Python utiliza Oracle Thin con wallet mTLS; el directorio debe
contener los archivos necesarios, incluidos `tnsnames.ora` y `ewallet.pem`.

Crea `.env` a partir de la plantilla solo si todavía no existe:

```powershell
if (Test-Path .\src\api\EcoGrid_API\.env) {
    Write-Host 'El archivo .env ya existe: no se ha modificado.'
} else {
    Copy-Item .\src\api\EcoGrid_API\.env.example .\src\api\EcoGrid_API\.env
}
notepad .\src\api\EcoGrid_API\.env
```

Edita la copia local con los valores facilitados por el equipo:

| Variables | Configuración |
|---|---|
| `ORACLE_ENABLED` | `true` para que FastAPI persista datos en la base autorizada. |
| `ORACLE_USER`, `ORACLE_PASSWORD` | Usuario y contraseña Oracle de FastAPI. |
| `ORACLE_DSN` | Alias TNS del servicio de la base. |
| `ORACLE_WALLET_DIR`, `ORACLE_WALLET_PASSWORD` | Carpeta del wallet y su contraseña cuando sea necesaria. |
| `DB_URL` | URL JDBC con el alias de Spring, por ejemplo `jdbc:oracle:thin:@<alias_tns>`, reemplazando el marcador. |
| `DB_USERNAME`, `DB_PASSWORD` | Usuario y contraseña Oracle de Spring. |
| `TNS_ADMIN` | Carpeta del wallet utilizado por Spring. |
| `SPRING_PREDICTIONS_API_KEY`, `PREDICTIONS_API_KEY` | La misma clave privada para FastAPI y Spring. |
| `TENANT_CIF` | CIF configurado para la instancia de prueba. |
| `PREDICTION_MODEL_PATH`, `PREDICTION_MODEL_ID` | Ruta del modelo acordado e identificador existente en la tabla `MODELOSML`. |
| `SPRING_PORT`, `SPRING_API_BASE_URL` | Usa el puerto `8080` y la URL `http://127.0.0.1:8080` para la configuración habitual. |

El dashboard está configurado para conectarse a Spring en `localhost:8080`.
Si cambias ese puerto, también hay que adaptar su configuración. La ruta del
wallet de Spring se indica en `TNS_ADMIN`; no es necesario añadirla a `DB_URL`.
El modelo indicado debe existir y ser compatible con las features y
dependencias del servicio.

No subas ni compartas el `.env`, los entornos virtuales, el wallet, las
contraseñas ni las claves. Si se ha divulgado una credencial, rótala. La
eliminación de un archivo de la versión actual de Git no lo elimina del
historial.

## 6. Arrancar la aplicación

Comprueba que los puertos de Spring (`8080`), FastAPI (`8000`) y el dashboard
(`5500`) estén libres. En la ventana de PowerShell donde configuraste
`JAVA_HOME`, desde la raíz del proyecto:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\iniciar_ecogrid.ps1
```

El lanzador comprueba archivos, puertos y dependencias principales, abre una
ventana para cada servicio, espera sus respuestas HTTP y abre el dashboard. No
crea el entorno virtual ni instala las dependencias. La primera descarga de
Maven puede tardar varios minutos.

Para arrancar solo el backend con un JAR proporcionado, consulta la
[guía del backend local](docs/guia_backend_local.md).

FastAPI activa su planificador automáticamente. Con `ORACLE_ENABLED=true`,
las tareas pueden insertar o actualizar datos y generar o guardar predicciones
en la base configurada. Utiliza únicamente una base de pruebas autorizada.

## 7. Comprobar el funcionamiento

1. Abre `http://localhost:5500/index.html` e inicia sesión con la cuenta de
   prueba facilitada.
2. Comprueba Spring en `http://localhost:8080/api/health`.
3. Comprueba FastAPI en `http://127.0.0.1:8000/health`. El campo
   `oracle_enabled` indica la configuración, no confirma una conexión.
4. En la ventana de FastAPI, verifica que una tarea muestra
   `Persistencia Oracle completada` y que no hay errores anteriores. El mensaje
   `Job executed successfully`, por sí solo, no confirma que se hayan guardado
   datos.
5. Comprueba las predicciones guardadas en el dashboard. El planificador puede
   no generar una nueva si registra una ejecución correcta en las últimas
   24 horas. El horizonte comprende 24 horas posteriores a la última
   observación disponible; no tiene por qué coincidir con un día natural.

Las respuestas HTTP de salud no comprueban por sí solas todo el flujo ni la
ejecución del modelo.

## 8. Detener la aplicación y resolver problemas

Pulsa **Ctrl+C en cada una de las tres ventanas** y espera a que se detengan
los servicios. Si el lanzador falla tras abrir alguna ventana, cierra
manualmente las que haya abierto antes de repetir.

- **`JAVA_HOME` incorrecto:** revisa que apunte al JDK y vuelve a configurarlo
  en la ventana desde la que ejecutarás el lanzador.
- **Puerto ocupado:** identifica y cierra únicamente el servicio que lo usa.
- **DLL de Python bloqueada:** revisa el mensaje y las políticas de seguridad
  con el administrador del equipo.
- **Fallo Oracle:** comprueba el alias, el wallet, las rutas, las credenciales y
  el acceso a la base sin publicar datos privados. Una conexión de Spring no
  demuestra que Python también esté conectado.
- **Error del modelo:** revisa la ruta, el ID, las features y la compatibilidad
  de las librerías con el equipo responsable.

## Estructura principal

```text
EcoGrid-Analytics/
├── iniciar_ecogrid.ps1           # Lanzador conjunto para Windows
├── start_ecogrid_api.ps1         # Arranque de FastAPI
├── docs/                         # Documentación del proyecto
├── environment/                  # Configuración del entorno de análisis
├── src/
│   ├── api/
│   │   ├── EcoGrid_API/          # FastAPI, ingesta y predicción
│   │   └── backend/              # Spring Boot y Maven Wrapper
│   ├── dashboard/                # Interfaz web
│   ├── data/                     # Notebooks de datos y entrenamiento
│   ├── models/                   # Artefactos de modelos
│   └── script/                   # Servidor local del dashboard
└── README.md
```
