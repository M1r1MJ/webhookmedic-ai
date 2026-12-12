# WebhookMedic AI

**La sala de urgencias de tus integraciones.** Cuando un pedido de tu tienda en línea no llega al ERP,
WebhookMedic te dice por qué en palabras claras y te deja reenviarlo corregido con un clic.

| | |
|---|---|
| **Demo en vivo** | **https://d3doyzlrsrzb4j.cloudfront.net/** |
| **Reto** | Reto 5: Productividad laboral, Hackathon AWS desde Cero |
| **Para quién** | Equipos de sistemas que conectan una tienda en línea con su ERP |
| **Hecho con** | Amazon API Gateway, AWS Lambda, Amazon SQS, Amazon DynamoDB, AWS Systems Manager Parameter Store, Amazon Bedrock (Nova Lite), Amazon S3 y Amazon CloudFront, desplegados con AWS CDK |

> Todos los datos de la demo son **sintéticos**: la tienda y el ERP son simulados, y los clientes, correos
> y RFC son inventados.

## El problema

Una tienda en línea avisa de cada pedido nuevo al ERP mediante un *webhook*. Cuando algo sale mal
(el ERP cambió su contrato y ahora exige el RFC, está caído, rechaza la firma o el pedido llega
incompleto), el pedido se pierde en silencio o se queda en un log técnico. Alguien del equipo de
sistemas tiene que:

1. darse cuenta de que algo falló,
2. buscar el pedido entre logs de varios servicios,
3. descifrar un error como `422 {"code":"VALIDATION","fields":["customer.rfc"]}`,
4. armar el pedido corregido a mano y volver a enviarlo.

Eso son horas por incidente, y mientras tanto el pedido no se factura ni se surte.

## La solución

WebhookMedic se coloca entre la tienda y el ERP y trata cada pedido como un paciente:

- **Recibe** cada webhook, verifica su firma HMAC y lo guarda antes de hacer nada más, así ningún pedido se pierde.
- **Entrega** el pedido al ERP de forma asíncrona, con reintentos y espera creciente. Si el ERP sigue
  fallando, el pedido pasa a **terapia intensiva** (cola DLQ) en lugar de perderse.
- **Diagnostica** cada falla: primero con reglas deterministas (gratis y exactas) y después con
  **Amazon Nova Lite**, que la explica en español claro sin contradecir a las reglas.
- **Receta** la corrección: muestra el pedido original contra el corregido, renglón por renglón,
  y permite reenviarlo desde la página.

En la página, el operador ve de un vistazo cuántos pedidos están sanos, en observación, en terapia
intensiva o sin identificación válida, y resuelve cada uno sin abrir una consola ni leer un log.

### Pruébalo en 2 minutos

1. Abre la [demo](https://d3doyzlrsrzb4j.cloudfront.net/) y entra a **Consultorio de pruebas**.
2. Elige el pedido **Sin RFC** y el ERP **Contrato nuevo: exige RFC**, y pulsa **Enviar pedido de prueba**.
3. Vuelve a la **Sala de urgencias**: el pedido aparece como *Necesita receta*. Ábrelo.
4. Lee el diagnóstico, abre la receta, completa el RFC (por ejemplo `XAXX010101000`) y reenvía.
5. El pedido pasa a **De alta**: el ERP lo aceptó. La comparación muestra exactamente qué cambió.

Prueba también el ERP **Fuera de servicio (503)**: el pedido agota sus 3 intentos y llega a terapia
intensiva, y WebhookMedic aclara que el pedido está bien y basta con reenviarlo. Los modos de falla del ERP
vuelven solos a *Sano* a los 10 minutos.

## Capturas

**Sala de urgencias:** pulso del sistema, censo de pacientes por estado y bitácora de ingresos.

![Sala de urgencias de WebhookMedic: monitor, censo de pacientes y bitácora](docs/img/tablero.png)

**Expediente:** comparación del pedido original contra el corregido. La receta agregó el RFC que exigía el ERP.

![Expediente de un pedido: comparación del pedido original contra el corregido](docs/img/expediente.png)

**Consultorio de pruebas:** elige cómo llega el pedido y cómo se porta el ERP para provocar fallas reales.

![Consultorio de pruebas: escenarios de la tienda y modos del ERP](docs/img/consultorio.png)

## Arquitectura

```mermaid
flowchart LR
    OPER["Operador<br/>(navegador)"]
    TIENDA["Tienda en línea<br/>(simulada: StoreFn)"]

    subgraph WEB["Página web"]
        CF["Amazon CloudFront<br/>HTTPS + cabeceras de seguridad"]
        S3[("Amazon S3<br/>bucket privado")]
    end

    subgraph APIGW["Amazon API Gateway (REST)"]
        WH["POST /webhook/{source}<br/>firma HMAC"]
        EV["GET /events<br/>POST /events/{id}/replay<br/>API key"]
        LB["POST /simulate<br/>GET/PUT /erp-mode<br/>API key"]
    end

    APIFN["AWS Lambda<br/>ApiFn"]
    LABFN["AWS Lambda<br/>LabFn"]
    Q["Amazon SQS<br/>cola de pedidos"]
    DLQ["Amazon SQS<br/>DLQ: terapia intensiva"]
    WORKER["AWS Lambda<br/>WorkerFn"]
    ERP["AWS Lambda<br/>ErpFn (ERP simulado)"]
    DDB[("Amazon DynamoDB<br/>Events + DiagnosisCache")]
    SSM["SSM Parameter Store<br/>secreto HMAC + modo del ERP"]
    NOVA["Amazon Bedrock<br/>Nova Lite"]

    OPER -->|"1 · carga la página"| CF
    CF -->|"OAC"| S3
    OPER -->|"2 · consulta y reenvía"| EV
    OPER -->|"provoca fallas"| LB
    LB --> LABFN
    LABFN -->|"invoca"| TIENDA
    LABFN -->|"cambia el modo"| SSM
    TIENDA -.->|"firma con el secreto"| SSM
    TIENDA -->|"3 · pedido firmado"| WH
    WH --> APIFN
    EV --> APIFN
    APIFN -.->|"lee el secreto"| SSM
    APIFN -->|"guarda"| DDB
    APIFN -->|"4 · encola"| Q
    Q --> WORKER
    Q -->|"3 intentos fallidos"| DLQ
    WORKER -->|"5 · entrega"| ERP
    ERP -.->|"lee su modo"| SSM
    WORKER -->|"6 · diagnóstico: reglas y luego IA"| NOVA
    WORKER -->|"estado, diagnóstico y receta"| DDB
```

El camino de un pedido:

1. El operador abre la página, que CloudFront sirve desde un bucket S3 privado.
2. La página consulta la API con una key de demo de cuota limitada.
3. La tienda firma cada pedido con HMAC-SHA256 y lo envía a `POST /webhook/{source}`.
4. `ApiFn` valida la firma y la ventana de tiempo, guarda el pedido en DynamoDB y lo encola en SQS.
   Responde de inmediato, aunque el ERP esté caído.
5. `WorkerFn` entrega el pedido al ERP. Si falla con un error temporal (503, 429, timeout), reintenta
   con espera creciente de 10, 30 y 60 s. Al tercer intento fallido, SQS lo mueve a la DLQ.
6. Si el ERP rechaza el pedido, `WorkerFn` arma el diagnóstico y la receta y los guarda junto al pedido.
   El operador corrige y reenvía con `POST /events/{id}/replay`, y el ciclo vuelve a empezar.

### Diagnóstico: reglas primero, IA después

- **Reglas** (`lambda_src/rules.py`): reconocen las fallas conocidas (firma ausente, vencida o
  alterada; campo faltante o inválido; códigos HTTP 401/403, 409, 422, 429, 5xx y timeout). Deciden el
  estado, si se puede reintentar y la receta. Son gratis, deterministas y se prueban con `pytest`.
- **Nova Lite** (`lambda_src/nova.py`): redacta la explicación para una persona, con causa, impacto y
  pasos sugeridos. Recibe el veredicto de las reglas y tiene instrucciones de no contradecirlo.
- **Caché**: la llave depende solo de la *forma* del error (regla, código HTTP y campos), no de los datos
  del pedido. La misma falla repetida no vuelve a llamar al modelo; la caché dura 7 días en DynamoDB.

## Cómo se usan los servicios de AWS

| Servicio | Para qué se usa y por qué se eligió |
|---|---|
| **Amazon API Gateway** (REST) | Recibe los webhooks y expone la API del operador. Se eligió REST por sus API keys con planes de uso (cuota diaria y límite por segundo), que protegen la demo pública sin servidor propio. |
| **AWS Lambda** (Python 3.13, arm64) | Cinco funciones pequeñas con un rol IAM cada una: recepción, entrega, ERP simulado, tienda simulada y consultorio. Se paga solo por uso y no hay servidores que mantener. |
| **Amazon SQS** con DLQ | Separa la recepción de la entrega: el webhook responde aunque el ERP esté caído. La visibilidad controla los reintentos y la DLQ guarda los pedidos que agotaron 3 intentos, sin perder ninguno. |
| **Amazon DynamoDB** | Guarda cada pedido con su historial, diagnóstico y receta (tabla `Events`, con TTL de 30 días) y la caché de diagnósticos de Nova (`DiagnosisCache`). Bajo demanda: cuesta cero sin tráfico. |
| **AWS Systems Manager Parameter Store** | Guarda el secreto HMAC como SecureString, fuera del código, y la configuración del ERP simulado. Las funciones lo leen en tiempo de ejecución, y no requiere un servicio adicional de pago. |
| **Amazon Bedrock**: Amazon Nova Lite | Convierte el veredicto técnico en una explicación clara en español. Se eligió Nova Lite por su bajo costo y latencia, suficientes para textos cortos; el permiso IAM está limitado a ese modelo. |
| **Amazon S3** | Aloja la página (HTML, CSS y JS sin compilación) en un bucket **privado**, cifrado y sin acceso público. |
| **Amazon CloudFront** | Sirve la página por HTTPS con caché en el borde, lee el bucket con Origin Access Control y agrega las cabeceras de seguridad. Su capa siempre gratuita cubre de sobra la demo. |
| **AWS CDK** (Python) y **CloudFormation** | Toda la infraestructura es código en `infra/stack.py`, revisable con `cdk diff` y probada con `pytest` antes de cada despliegue. |
| **Amazon CloudWatch Logs** | Un grupo de logs por función, con retención de una semana para acotar costo. |

## Seguridad

- **Firma HMAC en cada webhook.** `X-Signature: sha256=HMAC_SHA256(secreto, "{timestamp}.{body}")`,
  comparada en tiempo constante, con una ventana de 5 minutos contra repeticiones. Un pedido sin firma,
  con firma falsa o alterado queda como *firma inválida* y **nunca** llega al ERP.
- **Secreto fuera del código.** El secreto HMAC vive en SSM Parameter Store (SecureString). Se crea con
  un script que no lo imprime y no está en el repositorio ni en el template de CloudFormation.
- **IAM de mínimo privilegio.** Cada Lambda tiene su propio rol, sin políticas administradas ni
  `Resource: "*"`. Por ejemplo, `WorkerFn` solo puede invocar el modelo `amazon.nova-lite-v1:0` en
  us-east-2, y `LabFn` solo puede escribir el parámetro del ERP, nunca el secreto. Cada comodín
  que queda está justificado en [Permisos IAM](#permisos-iam).
- **Página endurecida.** Bucket S3 privado, accesible solo desde **esta** distribución de CloudFront
  (OAC, con condiciones `AWS:SourceArn` y `AWS:SourceAccount`) y solo por TLS. La política de
  cabeceras agrega HSTS, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`
  y una **CSP** sin scripts en línea ni `eval`, que solo permite conectarse a esta API.
- **CORS de un solo origen.** La API solo acepta peticiones del navegador desde el dominio de CloudFront.
  El webhook no tiene CORS.
- **Cuota y límites.** La key de demo, la única que viaja en la página, tiene un plan propio de **5,000
  llamadas al día** y **2 por segundo** (ráfaga 5), y solo toca datos sintéticos. La key de operador es
  otra y nunca llega al navegador. La página reduce su ritmo de consulta (cada 12 s), se pausa con la
  pestaña oculta y se detiene tras 5 minutos sin actividad.
- **Key fuera del repo.** `web/config.js` se genera al publicar y está en `.gitignore`.
- **Datos sintéticos.** La demo no procesa información real de clientes.

## Costo

Todo es *serverless* y bajo demanda: sin tráfico, el costo es prácticamente cero.

| Escenario | Costo mensual estimado |
|---|---|
| Uso normal de la demo (jurado, pruebas) | centavos de dólar |
| Peor caso: alguien agota la key de demo **todos los días**, todo con `POST /simulate` de 5 pedidos (≈25,000 pedidos al día) | **≈ US$14–15** |

Desglose del peor caso: DynamoDB ≈ US$7.5, API Gateway ≈ US$3.2, CloudWatch Logs ≈ US$1.3, SQS ≈ US$0.8,
Lambda ≈ US$0.5–1 y Nova Lite menos de US$1, gracias a la caché. CloudFront y S3 suman ≈ US$0: la
página pesa unos 530 KB, se cachea en el borde y la capa siempre gratuita de CloudFront incluye 1 TB y
10 millones de peticiones al mes. La cuota de la key de demo es el tope que hace predecible este peor caso.

## Estructura del repositorio

```
app.py, cdk.json          aplicación CDK (región us-east-2, etiqueta project=webhookmedic-ai)
infra/stack.py            toda la infraestructura
lambda_src/               código de las Lambdas: api, worker, rules, nova, erp, store, lab, common
web/                      página del operador: HTML, CSS y JS puros, sin compilación
scripts/                  crear el secreto HMAC, generar config.js y publicar la página
tests/                    pruebas de las Lambdas, del template y del script de publicación
docs/img/                 capturas de la demo
```

---

## Operación y detalles técnicos

Esta sección es para quien quiera desplegar, operar o limpiar el proyecto. Todo corre en **us-east-2**
con el perfil `mi-perfil`. Ningún despliegue se hace sin revisar antes el plan, el `cdk diff` y el costo.

### Contrato del webhook

- **Región:** us-east-2. **Modelo:** `amazon.nova-lite-v1:0` (permiso IAM limitado a ese ARN).
- **Secreto HMAC:** SSM SecureString `/webhookmedic/hmac-secret`.
- **Firma:** `X-Timestamp: <epoch>` y `X-Signature: sha256=hex(HMAC_SHA256(secreto, "{timestamp}.{body}"))`, con una ventana de 5 min.
- **Estados:** `firma_invalida`, `en_cola`, `entregado`, `reintentando`, `fallido` (no reintentable), `en_dlq`.
- **Fallas del ERP:** parámetro `/webhookmedic/erp-config` (`ok`, `random`, `http_500`, `http_503`, `http_429`, `http_401`, `http_409`, `timeout`, `schema_v2`).

### Desarrollo local

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
npm install                      # CDK CLI local (sin instalación global)
$env:AWS_PROFILE = "mi-perfil"
npx aws-cdk synth --strict
npx aws-cdk diff
```

### Despliegue (requiere aprobación)

Todo en us-east-2 con el perfil `mi-perfil`. Los pasos 1 a 3 no cambian nada en AWS.

```powershell
$env:AWS_PROFILE = "mi-perfil"

# 1. Tests y síntesis estricta
.venv\Scripts\python -m pytest -q
npx aws-cdk synth --strict

# 2. Auditoría IAM: revisar que no haya Resource "*" ni acciones con comodín injustificadas
#    (ver la sección "Permisos IAM" más abajo)

# 3. Revisar cambios
npx aws-cdk diff WebhookMedicStack

# 4. Crear el secreto HMAC (SecureString; el valor nunca se imprime). Idempotente.
.venv\Scripts\python scripts\create_hmac_secret.py

# 5. Desplegar
npx aws-cdk deploy WebhookMedicStack
```

#### URL de la API y API key de operador

Despliegue actual (us-east-2): `https://3m132ewlmf.execute-api.us-east-2.amazonaws.com/v1/`

Nota: el perfil usa `aws login`, por eso boto3 necesita `botocore[crt]` (ya incluido en `requirements-dev.txt`).

```powershell
# URL de la API (salida ApiUrl del stack)
aws cloudformation describe-stacks --stack-name WebhookMedicStack `
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text

# ID de la API key (no es secreto)
$keyId = aws cloudformation describe-stacks --stack-name WebhookMedicStack `
  --query "Stacks[0].Outputs[?OutputKey=='OperatorApiKeyId'].OutputValue" --output text

# Valor de la API key: se guarda en una variable, sin imprimirlo en pantalla
$env:WM_API_KEY = aws apigateway get-api-key --api-key $keyId --include-value --query value --output text

# Uso
$api = aws cloudformation describe-stacks --stack-name WebhookMedicStack `
  --query "Stacks[0].Outputs[?OutputKey=='ApiUrl'].OutputValue" --output text
Invoke-RestMethod -Uri "${api}events?limit=10" -Headers @{ "x-api-key" = $env:WM_API_KEY }
```

No pegues la API key en el código, en commits ni en el chat. Si se filtra, cambia el ID del construct `OperatorKey` y el `api_key_name` en `infra/stack.py` (por ejemplo `OperatorKey2`) y vuelve a desplegar: CloudFormation crea una key nueva y borra la anterior.

#### Permisos IAM

No hay políticas administradas ni `Resource: "*"`. Cada Lambda tiene su propio rol:

| Rol | Acciones | Recurso |
|---|---|---|
| todas | `logs:CreateLogStream`, `logs:PutLogEvents` | solo su log group (`log-group:<nombre>:*`, el `*` son los streams de ese grupo) |
| ApiFn | `dynamodb:PutItem/GetItem/UpdateItem` | tabla Events |
| ApiFn | `dynamodb:Query` | índice `Events/index/by_time` |
| ApiFn | `sqs:SendMessage` (+ `GetQueueAttributes`, `GetQueueUrl`) | cola principal |
| ApiFn, StoreFn | `ssm:GetParameter` | `/webhookmedic/hmac-secret` |
| WorkerFn | `dynamodb:GetItem/UpdateItem` | tabla Events |
| WorkerFn | `dynamodb:GetItem/PutItem` | tabla DiagnosisCache |
| WorkerFn | `lambda:InvokeFunction` | ErpFn (sin versiones ni alias) |
| WorkerFn | `bedrock:InvokeModel` | `arn:aws:bedrock:us-east-2::foundation-model/amazon.nova-lite-v1:0` |
| WorkerFn | `sqs:ReceiveMessage/DeleteMessage/ChangeMessageVisibility` (+ lectura de atributos) | cola principal |
| ErpFn | `ssm:GetParameter` | `/webhookmedic/erp-config` |
| LabFn | `lambda:InvokeFunction` | StoreFn (sin versiones ni alias) |
| LabFn | `ssm:GetParameter`, `ssm:PutParameter` | `/webhookmedic/erp-config` (nunca el secreto HMAC) |

Política del bucket de la página (paso 3), no es un rol:

| Principal | Acción | Recurso | Condición |
|---|---|---|---|
| `cloudfront.amazonaws.com` | `s3:GetObject` | `WebBucket/*` | `AWS:SourceArn` = esta distribución **y** `AWS:SourceAccount` = esta cuenta |
| cualquiera | `Deny s3:*` | bucket y objetos | si la conexión no usa TLS |

Comodines que quedan, todos justificados:
- Política de las colas SQS y del bucket web: `Deny sqs:*` / `Deny s3:*` a cualquier principal si la conexión no usa TLS. Es una negación que solo restringe.
- Bucket web: `WebBucket/*` en el `s3:GetObject` de CloudFront, porque son todos los archivos de la página; solo lo puede usar esta distribución.
- Log groups: `:*` al final del ARN, porque los nombres de los log streams se generan en tiempo de ejecución.
- Permisos de API Gateway para invocar ApiFn: `POST/webhook/*`, `GET/events/*` y `POST/events/*/replay`, porque `*` es el parámetro de ruta (`{source}`, `{id}`). Están limitados a esta API y al stage `v1`; los de `test-invoke-stage` están desactivados.

### Página del operador

La página (`web/`) es HTML, CSS y JavaScript puro, sin compilación. Muestra la sala de urgencias:
pedidos, diagnóstico, receta y reenvío, más un consultorio para provocar fallas.

> **Todos los datos son sintéticos.** Los pedidos los genera la tienda simulada (`StoreFn`) con
> clientes, correos y RFC inventados, y el ERP también es simulado. No se procesa información real.

#### Rutas nuevas (requieren API key)

| Ruta | Lambda | Qué hace |
|---|---|---|
| `POST /simulate` `{"scenario","count":1..5}` | LabFn | Invoca la tienda simulada, que firma y manda pedidos al webhook |
| `GET /erp-mode` | LabFn | Lee el modo del ERP simulado |
| `PUT /erp-mode` `{"mode","failure_rate"}` | LabFn | Cambia el modo del ERP simulado (lista cerrada de modos) |

`LabFn` es una función aparte para que solo ella pueda invocar la tienda y escribir la configuración del ERP.

#### Key de demo y CORS

- **Key de demo** (`webhookmedic-demo-key`): plan propio de **5,000 llamadas al día**, 2 rps (ráfaga 5).
  Es distinta de la key de operador y es la única que usa la página. Como toda key que viaja en un
  navegador, quien abra la página puede verla: por eso tiene cuota y límite de 2 rps y solo toca datos
  sintéticos. La cuota es **compartida** por todos los visitantes; si se agota, la página muestra el
  aviso de cuota (429) hasta el día siguiente (UTC).
- **CORS**: un solo origen, `https://<distribución>.cloudfront.net` (salida `WebOrigin`), que el stack
  toma de su propia distribución. No hay comodines ni `http://`; la síntesis falla si se intenta. El
  contexto `web_origin` de `cdk.json` solo existe para un dominio propio futuro (debe ser `https://`).
  Por eso, con la API real, la página **solo funciona desde CloudFront**; en local usa datos de ejemplo.
- Los errores de API Gateway (403 sin key, 429 por cuota) también llevan la cabecera CORS para que la
  página muestre un mensaje claro.

#### Ritmo de consulta de la página

Consulta la API cada 12 s, se pausa cuando la pestaña no está visible y se detiene tras 5 minutos
sin actividad del usuario (aparece el botón **Actualizar** para reanudarla). Así una pestaña olvidada
no gasta la cuota de la key de demo. Los modos de falla del ERP vencen solos a los 10 minutos
(`expires_at` en `/webhookmedic/erp-config`) y el ERP vuelve a `ok`.

Probar en local (datos de ejemplo; la API real solo acepta el origen de CloudFront):

```powershell
cd web
..\.venv\Scripts\python -m http.server 8765 --bind 127.0.0.1   # http://127.0.0.1:8765/?ejemplo
```

### Publicación con S3 y CloudFront

```
navegador --HTTPS--> CloudFront (index.html, cabeceras de seguridad) --OAC firmado--> S3 privado
    |
    +--fetch con x-api-key (CORS solo para el dominio de CloudFront)--> API Gateway
```

| Pieza | Configuración |
|---|---|
| Bucket `WebBucket` | Privado: Block Public Access completo, propietario forzado (sin ACL), cifrado SSE-S3, solo TLS. Sin hosting de sitio web. |
| Acceso de CloudFront | Origin Access Control (firma SigV4 siempre). La política del bucket solo admite `s3:GetObject` de **esta** distribución en **esta** cuenta. |
| Distribución `WebDist` | `index.html` como documento raíz, HTTP→HTTPS, solo GET/HEAD, compresión, HTTP/2 y 3, clase de precio 100 (Norteamérica y Europa). Usa el dominio `*.cloudfront.net` con su certificado. |
| Caché `WebCache` | TTL mínimo 0, así CloudFront respeta el `Cache-Control` de cada archivo; solo `?v=` entra en la llave de caché. |
| Cabeceras `WebSecurityHeaders` | HSTS (1 año, subdominios), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: strict-origin-when-cross-origin`, `Permissions-Policy` sin cámara/micrófono/ubicación/pagos, y CSP (abajo). |

CSP: `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:;
font-src 'self'; connect-src 'self' https://<api>.execute-api.us-east-2.amazonaws.com; object-src 'none';
base-uri 'self'; form-action 'none'; frame-ancestors 'none'`. Sin scripts en línea ni `eval`; la página
solo puede conectarse a esta API. `'unsafe-inline'` en estilos es por los atributos `style` que genera la
página (no permite ejecutar código).

CloudFront es un servicio global (su API vive en us-east-1), pero el stack y el bucket están en us-east-2.
No se usa Lambda@Edge ni recursos en otras regiones.

#### Publicar o actualizar la página

```powershell
$env:AWS_PROFILE = "mi-perfil"
.venv\Scripts\python scripts\publish_web.py --dry-run   # muestra qué subiría y con qué caché
.venv\Scripts\python scripts\publish_web.py             # genera config.js, sube, borra lo viejo e invalida /*
```

`publish_web.py`:
1. Lee las salidas del stack (`WebBucketName`, `WebDistributionId`, `WebUrl`, `ApiUrl`, `DemoApiKeyId`).
2. Genera `web/config.js` con la key de demo (reutiliza `write_web_config.py`): **nunca la imprime** y se
   niega a escribir otra key que no sea `webhookmedic-demo-key`.
3. En la copia de `index.html` que sube, agrega `?v=<hash del contenido>` a cada CSS y JS, para que puedan
   tener caché larga sin que el navegador se quede con una versión vieja.
4. Sube con su `Content-Type` y este `Cache-Control`:

   | Archivos | Cache-Control |
   |---|---|
   | `index.html`, `config.js` | `no-cache, max-age=0, must-revalidate` (se revalidan siempre) |
   | `assets/css/*`, `assets/js/*` (versionados), `assets/fonts/*.woff2` | `public, max-age=31536000, immutable` |
   | licencias de las fuentes | `public, max-age=86400` |

5. Borra del bucket lo que ya no existe en `web/`, crea una invalidación `/*` y espera a que termine
   (`--no-wait` para no esperar).

No sube `config.example.js` ni archivos ocultos. `web/config.js` sigue en `.gitignore`: la key vive solo
en tu máquina y en el bucket privado, nunca en el repo. Si cambias una fuente, cámbiale el nombre (las
fuentes no llevan `?v=`).

`write_web_config.py` sigue sirviendo para generar solo `config.js` sin publicar.

### Demo por línea de comandos

```powershell
# Pedidos firmados desde la tienda simulada
aws lambda invoke --function-name <StoreFunctionName> --cli-binary-format raw-in-base64-out `
  --payload '{\"count\":3,\"scenario\":\"ok\"}' out.json

# Escenarios: ok, bad_payload, missing_rfc, bad_signature, tampered, expired_timestamp, missing_signature

# Hacer fallar al ERP
aws ssm put-parameter --name /webhookmedic/erp-config --type String --overwrite `
  --value '{\"mode\":\"random\",\"failure_rate\":0.5}'

# Consultar y reenviar (header x-api-key)
GET  <ApiUrl>events?status=fallido
GET  <ApiUrl>events/{id}
POST <ApiUrl>events/{id}/replay   body opcional: {"body": {...pedido corregido...}}
```

### Limpieza

El bucket no se borra solo (se evitó `autoDeleteObjects`, que crea otra Lambda con política
administrada). Hay que vaciarlo antes de destruir el stack:

```powershell
$env:AWS_PROFILE = "mi-perfil"
$bucket = aws cloudformation describe-stacks --stack-name WebhookMedicStack --region us-east-2 `
  --query "Stacks[0].Outputs[?OutputKey=='WebBucketName'].OutputValue" --output text
aws s3 rm "s3://$bucket" --recursive
npx aws-cdk destroy WebhookMedicStack
aws ssm delete-parameter --name /webhookmedic/hmac-secret --region us-east-2
```
