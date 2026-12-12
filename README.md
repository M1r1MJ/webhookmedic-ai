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

Comodines que quedan, todos justificados:
- Política de las colas SQS: `Deny sqs:*` a cualquier principal si la conexión no usa TLS. Es una negación que solo restringe.
- Log groups: `:*` al final del ARN, porque los nombres de los log streams se generan en tiempo de ejecución.
- Permisos de API Gateway para invocar ApiFn: `POST/webhook/*`, `GET/events/*` y `POST/events/*/replay`, porque `*` es el parámetro de ruta (`{source}`, `{id}`). Están limitados a esta API y al stage `v1`; los de `test-invoke-stage` están desactivados.

### Limpieza

```powershell
npx aws-cdk destroy WebhookMedicStack
aws ssm delete-parameter --name /webhookmedic/hmac-secret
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
