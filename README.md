# WebhookMedic AI

Copiloto que diagnostica webhooks y APIs que fallan, explica la causa en lenguaje claro y permite reenviar el evento corregido.

Proyecto para el Hackathon AWS desde Cero (Reto 5: Productividad laboral).

## Fase 1 — arquitectura

```
tienda simulada ──HMAC──▶ POST /webhook/{source} ──▶ DynamoDB Events ──▶ SQS ──▶ worker ──▶ ERP simulado
                           (firma inválida → firma_invalida)                │        │
                                                                           DLQ   reglas → Nova Lite (caché DynamoDB)

GET /events · GET /events/{id} · POST /events/{id}/replay   (API key de operador)
```

- **Región:** us-east-2. **Modelo:** `amazon.nova-lite-v1:0` (permiso IAM limitado a ese ARN).
- **Secreto HMAC:** SSM SecureString `/webhookmedic/hmac-secret`.
- **Firma:** `X-Timestamp: <epoch>` y `X-Signature: sha256=hex(HMAC_SHA256(secreto, "{timestamp}.{body}"))`, con una ventana de 5 min.
- **Estados:** `firma_invalida`, `en_cola`, `entregado`, `reintentando`, `fallido` (no reintentable), `en_dlq`.
- **Fallas del ERP:** parámetro `/webhookmedic/erp-config` (`ok`, `random`, `http_500`, `http_503`, `http_429`, `http_401`, `http_409`, `timeout`, `schema_v2`).

## Desarrollo

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
npm install                      # CDK CLI local (sin instalación global)
$env:AWS_PROFILE = "mi-perfil"
npx aws-cdk synth --strict
npx aws-cdk diff
```

## Despliegue (requiere aprobación)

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

### URL de la API y API key de operador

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

### Permisos IAM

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

## Fase 2 — página del operador

La página (`web/`) es HTML, CSS y JavaScript puro, sin compilación. Muestra la sala de urgencias:
pedidos, diagnóstico, receta y reenvío, más un consultorio para provocar fallas.

> **Todos los datos son sintéticos.** Los pedidos los genera la tienda simulada (`StoreFn`) con
> clientes, correos y RFC inventados, y el ERP también es simulado. No se procesa información real.

### Rutas nuevas (requieren API key)

| Ruta | Lambda | Qué hace |
|---|---|---|
| `POST /simulate` `{"scenario","count":1..5}` | LabFn | Invoca la tienda simulada, que firma y manda pedidos al webhook |
| `GET /erp-mode` | LabFn | Lee el modo del ERP simulado |
| `PUT /erp-mode` `{"mode","failure_rate"}` | LabFn | Cambia el modo del ERP simulado (lista cerrada de modos) |

`LabFn` es una función aparte para que solo ella pueda invocar la tienda y escribir la configuración del ERP.

### Key de demo y CORS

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

### Ritmo de consulta de la página

Consulta la API cada 12 s, se pausa cuando la pestaña no está visible y se detiene tras 5 minutos
sin actividad del usuario (aparece el botón **Actualizar** para reanudarla). Así una pestaña olvidada
no gasta la cuota de la key de demo. Los modos de falla del ERP vencen solos a los 10 minutos
(`expires_at` en `/webhookmedic/erp-config`) y el ERP vuelve a `ok`.

Probar en local (datos de ejemplo; la API real solo acepta el origen de CloudFront):

```powershell
cd web
..\.venv\Scripts\python -m http.server 8765 --bind 127.0.0.1   # http://127.0.0.1:8765/?ejemplo
```

## Paso 3 — publicación con S3 y CloudFront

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

### Publicar o actualizar la página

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

## Demo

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
